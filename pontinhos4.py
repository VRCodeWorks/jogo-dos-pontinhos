#!/usr/bin/env python3
"""
Jogo dos Pontinhos (traços) para 2 a 4 jogadores na mesma rede.

Como usar:
    python3 pontinhos4.py          (porta 8080)
    python3 pontinhos4.py 9000     (outra porta)

Depois cada jogador (até 4) abre no navegador o endereço que aparece no terminal.
Quem entrar depois do 4º fica assistindo.
Não precisa instalar nada além do Python 3.
"""
import json
import os
import random
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

# porta: a que for passada no comando; online, a que o site de hospedagem mandar (variável PORT)
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "8080"))
# chave do host para jogar online (variável ADMIN_KEY). Sem ela, o host é quem joga no próprio computador.
ADMIN_KEY = os.environ.get("ADMIN_KEY", "").strip()
MAX_PLAYERS = 4
GONE_AFTER = 45   # segundos sem sinal da página = jogador foi embora (lugar pode ser reaproveitado)
BUILD = secrets.token_hex(4)   # muda a cada vez que o servidor inicia
cond = threading.Condition()


# nível de dificuldade -> fração dos quadrados que escondem armadilha
LEVELS = {"facil": 0.08, "medio": 0.15, "dificil": 0.28}

# tipos de armadilha (cada quadrado sorteia um ao começar a partida)
#   relogio:      ponto conta, na próxima vez tem só CLOCK_SECONDS para jogar
#   gelo:         ponto conta, mas a vez acaba na hora (joga de novo na próxima rodada)
#   dedofraco:    não clicou forte: a linha não é marcada, sem ponto, e a vez passa
#   dedoquebrado: ponto conta, mais 1 linha que NÃO pode fechar quadrado
#   petista:      ponto conta, mas o petista rouba PETISTA_STEAL pontos
TRAP_KINDS = ["relogio", "gelo", "dedofraco", "dedoquebrado", "petista"]
CLOCK_SECONDS = 10
PETISTA_STEAL = 3
TRAP_SHOW = 5   # segundos que a tela da armadilha fica aberta; a bomba-relógio só conta depois


def new_game(size, starter, level="medio"):
    if level not in LEVELS:
        level = "medio"
    return {
        "size": size,
        "level": level,
        "started": False,  # False = aguardando jogadores (host configurando); True = em andamento
        "h":[[0] * size for _ in range(size + 1)],   # traços horizontais
        "v": [[0] * (size + 1) for _ in range(size)],  # traços verticais
        "boxes": [[0] * size for _ in range(size)],    # dono de cada quadrado
        "turn": starter,
        "starter": starter,
        "score": [0] * MAX_PLAYERS,
        "last": None,
        "over": False,
        "winners": [],
        "forced": 0,       # dedo quebrado: linhas obrigatórias restantes
        "safe": False,     # dedo quebrado: essas linhas não podem fechar quadrado
        "clock": [],       # relógio: lugares que terão tempo contado na próxima vez
        "deadline": None,  # relógio: prazo da vez atual (time.monotonic)
        "note": "",        # aviso curto para todos (ex.: "Fulano perdeu a vez")
        "trapped": [],     # armadilhas já reveladas [r, c, tipo]
        "event": None,     # último evento especial, para animar nos navegadores
        # desempate
        "moves": 0,                        # jogadas feitas
        "traps_hit": [0] * MAX_PLAYERS,    # armadilhas em que cada um caiu
        "reached": [0] * MAX_PLAYERS,      # jogada em que a pontuação de cada um mudou pela última vez
        "tiebreak": False,                 # True = tabuleiro de morte súbita
        "players": None,                   # morte súbita: só esses lugares jogam (None = todos)
        "main_score": None,                # morte súbita: placar da partida principal
        "main_reached": None,              # morte súbita: "reached" da partida principal
        "win_reason": "",                  # como o vencedor foi decidido
        # armadilhas escondidas [r, c, tipo]: nunca vão para os navegadores
        "traps": [[r, c, random.choice(TRAP_KINDS)] for r, c in random.sample(
            [(r, c) for r in range(size) for c in range(size)],
            max(1, round(size * size * LEVELS[level])))],
    }


state = {
    "version": 0,
    "tokens": {},                 # token -> lugar de 1 a 4 (não é enviado aos clientes)
    "names": {str(i): "" for i in range(1, MAX_PLAYERS + 1)},
    "game": new_game(5, 1),
    "eid": 0,
    "kicked": {},                 # token removido pelo host -> nome (fica no lobby assistindo)
    "requests": {},               # id do pedido -> {"token", "name"} (lobby pedindo para voltar)
    "host_away": False,           # host clicou em Sair: todos foram removidos
    "seen": {},                   # token -> última vez que a página deu sinal
    "polling": {},                # token -> quantas conexões abertas agora
}


def public():
    taken = set(state["tokens"].values())
    return {
        "version": state["version"],
        "build": BUILD,
        "seats": {str(i): i in taken for i in range(1, MAX_PLAYERS + 1)},
        "names": state["names"],
        "host_away": state["host_away"],
        "requests": [{"id": rid, "name": rq["name"]} for rid, rq in state["requests"].items()],
        "game": dict({k: v for k, v in state["game"].items() if k not in ("last", "traps", "deadline", "trap_until")},
                     time_left=time_left(), clock_seconds=CLOCK_SECONDS),
    }


def time_left():
    d = state["game"]["deadline"]
    return None if d is None else max(0.0, round(d - time.monotonic(), 1))


def seated():
    return sorted(set(state["tokens"].values()))


def playing():
    """Lugares que jogam agora (na morte súbita, só os empatados)."""
    only = state["game"].get("players")
    return [s for s in seated() if not only or s in only]


def next_seat(after):
    """Próximo jogador sentado depois de `after`, em ordem circular."""
    seats = playing()
    if not seats:
        return 1
    for s in seats:
        if s > after:
            return s
    return seats[0]


def free_seat(seat):
    """Tira o jogador do lugar `seat` (saiu ou foi removido).
    Os pontos dele deixam de contar: os quadrados ficam cinza, sem dono."""
    who = name_of(seat)
    for t in [t for t, s in state["tokens"].items() if s == seat]:
        del state["tokens"][t]
    state["names"][str(seat)] = ""
    g = state["game"]
    if not g["over"]:   # jogo terminado: o resultado final fica como está
        g["score"][seat - 1] = 0
        for row in g["boxes"]:
            for i, owner in enumerate(row):
                if owner == seat:
                    row[i] = -1   # -1 = quadrado de quem saiu
    while seat in g["clock"]:
        g["clock"].remove(seat)
    if g["turn"] == seat and g["started"] and not g["over"]:
        advance_turn(g, seat)   # castigo da armadilha não passa para o próximo
    elif g["turn"] == seat:
        g["turn"] = next_seat(seat)
    # morte súbita: se só sobrou um dos empatados, ele vence
    left = playing()
    if g["tiebreak"] and not g["over"] and len(left) == 1:
        finish(g, left, who + " saiu da morte súbita.")


def open_seat():
    """Um lugar livre (ou de jogador fantasma). 0 se não houver."""
    if state["game"]["started"]:
        return 0   # partida em andamento: quem chega fica assistindo
    taken = set(state["tokens"].values())
    free = [s for s in range(1, MAX_PLAYERS + 1) if s not in taken]
    if free:
        return free[0]
    # lugares cheios: reaproveita o de quem fechou a página sem clicar em Sair
    now = time.monotonic()
    gone = sorted(s for t, s in state["tokens"].items()
                  if t not in state["polling"] and now - state["seen"].get(t, 0) > GONE_AFTER)
    if gone:
        free_seat(gone[0])
        return gone[0]
    return 0


def sit(token, seat):
    state["tokens"][token] = seat
    state["seen"][token] = time.monotonic()
    if len(seated()) == 1:
        state["game"]["turn"] = seat


def bump():
    state["version"] += 1
    cond.notify_all()


def box_done(g, r, c):
    return g["h"][r][c] and g["h"][r + 1][c] and g["v"][r][c] and g["v"][r][c + 1]


def boxes_of(g, kind, r, c):
    """Quadrados (dentro do tabuleiro) que encostam neste traço."""
    n = g["size"]
    cand = [(r - 1, c), (r, c)] if kind == "h" else [(r, c - 1), (r, c)]
    return [(br, bc) for br, bc in cand if 0 <= br < n and 0 <= bc < n]


def would_close(g, kind, r, c):
    """True se fazer este traço (ainda vazio) fecharia algum quadrado."""
    lines = g[kind]
    lines[r][c] = 1
    try:
        return any(not g["boxes"][br][bc] and box_done(g, br, bc) for br, bc in boxes_of(g, kind, r, c))
    finally:
        lines[r][c] = 0


def free_lines(g):
    n = g["size"]
    return ([("h", r, c) for r in range(n + 1) for c in range(n) if not g["h"][r][c]] +
            [("v", r, c) for r in range(n) for c in range(n + 1) if not g["v"][r][c]])


def name_of(seat):
    return state["names"].get(str(seat)) or ("Jogador " + str(seat))


def advance_turn(g, frm):
    """Passa a vez para o próximo, aplicando a bomba-relógio (prazo)."""
    g["forced"], g["safe"], g["deadline"] = 0, False, None
    nxt = next_seat(frm)
    g["turn"] = nxt
    if nxt in g["clock"]:
        g["clock"].remove(nxt)
        # só começa a contar quando a tela da armadilha anterior sumir
        g["deadline"] = max(time.monotonic(), g.get("trap_until", 0)) + CLOCK_SECONDS
        note = "⏱️ " + name_of(nxt) + " tem só " + str(CLOCK_SECONDS) + " segundos para jogar"
        g["note"] = g["note"] + " · " + note if g["note"] else note


def check_casca(g):
    """Dedo quebrado: se só sobraram linhas que fecham quadrado, o castigo acaba e a vez passa."""
    if g["safe"] and g["forced"] > 0 and not any(not would_close(g, *ln) for ln in free_lines(g)):
        seat = g["turn"]
        g["note"] = "🤕 " + name_of(seat) + " não tinha linha sem fechar quadrado — vez passada"
        advance_turn(g, seat)


def clock_watch():
    """Relógio: quando o prazo estoura, a pessoa perde a vez."""
    while True:
        time.sleep(0.25)
        with cond:
            g = state["game"]
            if g["deadline"] is not None and time.monotonic() >= g["deadline"] and not g["over"]:
                seat = g["turn"]
                g["note"] = "💥 " + name_of(seat) + " demorou e perdeu a vez"
                advance_turn(g, seat)
                bump()


def do_move(seat, kind, r, c):
    g = state["game"]
    n = g["size"]
    if not g["started"]:
        return "A partida ainda não começou."
    if g["over"]:
        return "O jogo acabou."
    if len(playing()) < 2:
        return "Esperando mais jogadores."
    if seat != g["turn"]:
        return "Não é sua vez."
    if not ((kind == "h" and 0 <= r <= n and 0 <= c < n) or (kind == "v" and 0 <= r < n and 0 <= c <= n)):
        return "Jogada inválida."
    if g[kind][r][c]:
        return "Traço já feito."
    if g["safe"] and g["forced"] > 0 and would_close(g, kind, r, c):
        return "Dedo quebrado: essa linha fecharia um quadrado."
    g["deadline"] = None   # jogou a tempo
    g["note"] = ""
    g["moves"] += 1
    traps = {(t[0], t[1]): t[2] for t in g["traps"]}

    # dedo fraco: a linha que fecharia esse quadrado não é marcada e a vez passa
    g[kind][r][c] = seat
    weak = [(br, bc) for br, bc in boxes_of(g, kind, r, c)
            if not g["boxes"][br][bc] and box_done(g, br, bc) and traps.get((br, bc)) == "dedofraco"]
    if weak:
        g[kind][r][c] = 0
        g["traps"] = [t for t in g["traps"] if (t[0], t[1]) not in weak]   # só cai uma vez
        g["traps_hit"][seat - 1] += 1
        state["eid"] += 1
        g["event"] = {"id": state["eid"], "type": "trap", "seat": seat, "kinds": ["dedofraco"]}
        g["trap_until"] = time.monotonic() + TRAP_SHOW
        g["note"] = "👆 " + name_of(seat) + " teve dedo fraco: a linha não marcou e a vez passou"
        advance_turn(g, seat)
        return None

    closed, hits = 0, []
    for br, bc in boxes_of(g, kind, r, c):
        if not g["boxes"][br][bc] and box_done(g, br, bc):
            g["boxes"][br][bc] = seat
            g["score"][seat - 1] += 1
            closed += 1
            if (br, bc) in traps:
                hits.append(traps[(br, bc)])
                g["trapped"].append([br, bc, traps[(br, bc)]])

    g["last"] = {"kind": kind, "r": r, "c": c}
    if g["forced"] > 0:
        g["forced"] -= 1
        if g["forced"] == 0:
            g["safe"] = False

    # efeitos das armadilhas (o ponto do quadrado conta)
    lose_turn, stolen = False, 0
    for kind_hit in hits:
        if kind_hit == "dedoquebrado":
            g["forced"] += 1
            g["safe"] = True
        elif kind_hit == "gelo":
            lose_turn = True
        elif kind_hit == "relogio":
            g["clock"].append(seat)
        elif kind_hit == "petista":
            s = min(PETISTA_STEAL, g["score"][seat - 1])   # não fica negativo
            g["score"][seat - 1] -= s
            stolen += s
    if closed:
        g["reached"][seat - 1] = g["moves"]   # para o desempate "chegou primeiro"
    g["traps_hit"][seat - 1] += len(hits)
    if hits:
        state["eid"] += 1
        g["event"] = {"id": state["eid"], "type": "trap", "seat": seat, "kinds": hits, "stolen": stolen}
        g["trap_until"] = time.monotonic() + TRAP_SHOW
    if "petista" in hits:
        g["note"] = "🦹 O petista roubou " + str(stolen) + (" ponto" if stolen == 1 else " pontos") + " de " + name_of(seat)

    if lose_turn:
        advance_turn(g, seat)               # congelado: a vez acaba na hora
    elif closed == 0 and g["forced"] == 0:
        advance_turn(g, seat)               # fechou quadrado = joga de novo
    else:
        check_casca(g)

    # fim: quando ninguém mais consegue alcançar o líder (ou acabou o tabuleiro)
    remaining = sum(row.count(0) for row in g["boxes"])   # quadrados ainda abertos
    ranked = sorted(g["score"], reverse=True)
    # o líder ainda pode ser roubado pelos petistas escondidos
    risk = PETISTA_STEAL * sum(1 for tr, tc, k in g["traps"] if k == "petista" and not g["boxes"][tr][tc])
    if remaining == 0 or ranked[0] - risk > ranked[1] + remaining:
        resolve_end(g)
    return None


def finish(g, winners, reason=""):
    g["over"] = True
    g["forced"], g["safe"], g["deadline"] = 0, False, None
    g["winners"] = winners
    g["win_reason"] = reason
    state["eid"] += 1
    g["event"] = {"id": state["eid"], "type": "win", "seat": winners[0]}


def resolve_end(g):
    """Fim da partida: um vencedor, ou desempate.
    1º morte súbita (3×3 só entre os empatados); se empatar de novo:
    2º quem caiu em menos armadilhas; 3º quem chegou primeiro à pontuação na partida."""
    top = max(g["score"])
    tied = [i + 1 for i, sc in enumerate(g["score"]) if sc == top]
    if len(tied) == 1:
        return finish(g, tied, "Venceu a morte súbita!" if g["tiebreak"] else "")
    if not g["tiebreak"]:
        return start_tiebreak(g, tied, top)
    hits = g["traps_hit"]
    fewest = min(hits[s - 1] for s in tied)
    tied = [s for s in tied if hits[s - 1] == fewest]
    if len(tied) == 1:
        return finish(g, tied, "Morte súbita empatou. Desempate: caiu em menos armadilhas ("
                      + str(fewest) + (" armadilha)." if fewest == 1 else " armadilhas)."))
    reached = g["main_reached"] or g["reached"]
    first = min(reached[s - 1] for s in tied)
    tied = [s for s in tied if reached[s - 1] == first]
    if len(tied) == 1:
        return finish(g, tied, "Morte súbita empatou, e as armadilhas também. Desempate: chegou primeiro à pontuação final na partida.")
    finish(g, tied)   # empatou em tudo


def start_tiebreak(g, tied, top):
    """Empate: tabuleiro 3×3 de morte súbita só para os empatados."""
    nb = new_game(3, tied[0], g["level"])
    nb.update(started=True, tiebreak=True, players=tied, starter=g["starter"],
              main_score=g["score"][:], main_reached=g["reached"][:], traps_hit=g["traps_hit"][:])
    names = " e ".join(name_of(s) for s in tied)
    nb["note"] = "⚔️ Morte súbita entre " + names
    nb["trap_until"] = time.monotonic() + TRAP_SHOW
    state["eid"] += 1
    nb["event"] = {"id": state["eid"], "type": "tiebreak", "seat": tied[0], "players": tied, "score": top}
    state["game"] = nb


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # terminal silencioso

    def send_json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            data = PAGE.replace("__BUILD__", BUILD).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif url.path == "/petista.jpg":
            # foto da armadilha do petista (arquivo na mesma pasta do jogo)
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "petista.jpg"), "rb") as f:
                    data = f.read()
            except OSError:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "max-age=3600")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif url.path == "/state":
            try:
                v = int(parse_qs(url.query).get("v", ["-1"])[0])
            except ValueError:
                v = -1
            t = parse_qs(url.query).get("t", [""])[0]
            with cond:
                live = state["polling"]
                live[t] = live.get(t, 0) + 1   # página conectada agora = nunca é fantasma
                try:
                    cond.wait_for(lambda: state["version"] != v, timeout=25)
                finally:
                    live[t] -= 1
                    if not live[t]:
                        del live[t]
                    state["seen"][t] = time.monotonic()
                self.send_json(public())
        else:
            self.send_error(404)

    def is_admin(self):
        if ADMIN_KEY:
            # online: o host é quem abriu o link com ?host=CHAVE (o navegador guarda a chave)
            sent = unquote(self.headers.get("X-Host-Key", ""))
            return secrets.compare_digest(sent.encode(), ADMIN_KEY.encode())
        # em casa: host = quem abre o jogo no próprio computador que roda o servidor
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1", lan_ip())

    def do_POST(self):
        b = self.body()
        token = b.get("token") or ""
        with cond:
            seat = state["tokens"].get(token, 0)
            path = urlparse(self.path).path
            admin = self.is_admin()

            if path == "/join":
                if state["host_away"]:
                    if not admin:
                        # host saiu: ninguém entra até ele voltar
                        return self.send_json({"token": "", "seat": 0, "admin": False, "host_away": True})
                    state["host_away"] = False   # host voltou: sala aberta de novo
                    bump()
                if token in state["kicked"]:
                    # removido: fica no lobby assistindo (mesmo com F5) até o host aprovar
                    rid = next((i for i, rq in state["requests"].items() if rq["token"] == token), "")
                    return self.send_json({"token": token, "seat": 0, "kicked": True,
                                           "request": rid, "admin": admin})
                if not seat:
                    free = open_seat()
                    if free:
                        token = secrets.token_hex(12)
                        seat = free
                        sit(token, seat)
                        bump()
                return self.send_json({"token": token if seat else "", "seat": seat, "admin": admin})

            if path == "/leave":
                if admin:
                    # host saiu: remove todo mundo e a sala fica fechada até ele voltar
                    size, level = state["game"]["size"], state["game"]["level"]
                    state["tokens"].clear()
                    state["kicked"].clear()
                    state["requests"].clear()
                    for k in state["names"]:
                        state["names"][k] = ""
                    state["game"] = new_game(size, 1, level)
                    state["host_away"] = True
                    bump()
                elif seat:
                    free_seat(seat)
                    bump()
                return self.send_json({"ok": True})

            if path == "/kick":
                if not admin:
                    return self.send_json({"error": "Só o host pode remover jogadores."}, 403)
                try:
                    target = int(b.get("seat"))
                except (TypeError, ValueError):
                    target = 0
                if target in seated():
                    name = state["names"][str(target)] or ("Jogador " + str(target))
                    for t, s in state["tokens"].items():
                        if s == target:
                            state["kicked"][t] = name
                    free_seat(target)
                    bump()
                return self.send_json({"ok": True})

            if path == "/request":
                # removido pede para voltar ao jogo
                if token not in state["kicked"]:
                    return self.send_json({"error": "Nada para pedir."}, 400)
                rid = next((i for i, rq in state["requests"].items() if rq["token"] == token), "")
                if not rid:
                    rid = secrets.token_hex(4)
                    state["requests"][rid] = {"token": token, "name": state["kicked"][token]}
                    bump()
                return self.send_json({"request": rid})

            if path in ("/approve", "/deny"):
                if not admin:
                    return self.send_json({"error": "Só o host pode responder pedidos."}, 403)
                rq = state["requests"].pop(str(b.get("id")), None)
                if rq and path == "/approve":
                    free = open_seat()
                    if not free:
                        state["requests"][str(b.get("id"))] = rq   # mantém o pedido
                        return self.send_json({"error": "A partida já começou: dá para aprovar na próxima."
                                               if state["game"]["started"] else "Não há lugar livre."}, 400)
                    del state["kicked"][rq["token"]]
                    sit(rq["token"], free)
                    state["names"][str(free)] = rq["name"]
                bump()
                return self.send_json({"ok": True})

            if path == "/reset":
                # configura a partida (tamanho/dificuldade) e volta para "aguardando jogadores"
                if not admin:
                    return self.send_json({"error": "Só o host pode configurar a partida."}, 403)
                g = state["game"]
                try:
                    size = max(2, min(15, int(b.get("size", g["size"]))))
                except (TypeError, ValueError):
                    size = 5
                level = str(b.get("level", g["level"]))
                # quem começa só roda quando é uma partida nova de verdade
                starter = next_seat(g["starter"]) if g["started"] else g["starter"]
                state["game"] = new_game(size, starter, level)
                bump()
                return self.send_json({"ok": True})

            if path == "/start":
                if not admin:
                    return self.send_json({"error": "Só o host pode iniciar a partida."}, 403)
                g = state["game"]
                if g["started"]:
                    return self.send_json({"error": "A partida já começou."}, 400)
                if len(seated()) < 2:
                    return self.send_json({"error": "Precisa de pelo menos 2 jogadores."}, 400)
                g["started"] = True
                if g["starter"] not in seated():
                    g["starter"] = next_seat(g["starter"])
                g["turn"] = g["starter"]
                bump()
                return self.send_json({"ok": True})

            if not seat:
                return self.send_json({"error": "Você está só assistindo."}, 403)

            if path == "/name":
                state["names"][str(seat)] = str(b.get("name", ""))[:20].strip()
                bump()
                return self.send_json({"ok": True})

            if path == "/move":
                try:
                    err = do_move(seat, b.get("kind"), int(b.get("r")), int(b.get("c")))
                except (TypeError, ValueError):
                    err = "Jogada inválida."
                if err:
                    return self.send_json({"error": err}, 400)
                bump()
                return self.send_json({"ok": True})

        self.send_error(404)


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


PAGE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pontos</title>
<style>
  :root { --bg:#f5f5f3; --ink:#222; --mute:#5f5f5a; --dot:#444;
          --p1:#3f6fae; --p2:#c2643a; --p3:#3f8a46; --p4:#8a4f97; }
  * { box-sizing:border-box; }
  /* letras grandes e fortes: fáceis de ler de longe e no celular */
  body { margin:0; background:var(--bg); color:var(--ink);
         font:600 20px/1.35 system-ui, -apple-system, "Segoe UI", sans-serif;
         display:flex; justify-content:center; }
  main { width:100%; max-width:1180px; padding:16px 16px 40px; }
  /* pódio: o 1º no meio e mais alto, 2º à esquerda, 3º à direita, 4º no canto */
  .bar { max-width:680px; margin:0 auto; display:flex; justify-content:center; align-items:flex-end;
         gap:clamp(4px, 1.5vw, 10px); border-bottom:5px solid #8a8a84; }
  .p { flex:1 1 0; min-width:0; max-width:170px; display:flex; flex-direction:column; text-align:center; transition:opacity .3s; }
  .p .tag { visibility:hidden; width:max-content; margin:0 auto 4px; padding:1px 10px; border-radius:20px;
            background:var(--ink); color:#fff; font-size:clamp(12px, 3.4vw, 15px); font-weight:900; letter-spacing:.5px; }
  .p.on .tag { visibility:visible; }
  .p .md { font-size:clamp(24px, 7vw, 36px); line-height:1.1; min-height:1.1em; }
  .p .who { display:flex; align-items:center; justify-content:center; gap:2px; padding:0 2px 4px; }
  .p .nm { font-weight:900; font-size:clamp(14px, 4vw, 21px); line-height:1.15; overflow-wrap:break-word;
           display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  .p .yo { display:block; font-size:clamp(12px, 3.2vw, 14px); color:var(--mute); font-weight:800; }
  .p .step { border-radius:10px 10px 0 0; color:#fff; display:flex; justify-content:center; align-items:flex-start;
             padding-top:6px; transition:height .7s cubic-bezier(.3,1.4,.6,1); }
  .p.on .step { box-shadow:inset 0 0 0 4px rgba(0,0,0,.55); }
  .p .sc { font-weight:900; font-size:clamp(24px, 7vw, 38px); line-height:1.1; font-variant-numeric:tabular-nums;
           text-shadow:0 2px 0 rgba(0,0,0,.3); }
  .p .kick { display:none; border:0; background:transparent; color:var(--mute); padding:0 2px; line-height:1; font-size:20px; flex:none; }
  .p .kick:hover { color:#c0392b; }
  .p.can-kick .kick { display:inline-block; }
  /* tabuleiro no meio, legenda das armadilhas dos dois lados (embaixo no celular) */
  .stage { display:flex; gap:20px; align-items:flex-start; justify-content:center; }
  .stage .wrap { flex:0 1 auto; min-width:0; margin:0; order:2; }
  .legend { flex:0 0 260px; background:#fff; border:2px solid #ddd; border-radius:12px; padding:12px 14px; }
  #legL { order:1; }
  #legR { order:3; }
  .legend h3 { margin:0 0 4px; font-size:22px; font-weight:900; }
  .legend .tr { display:flex; gap:10px; align-items:flex-start; padding:9px 0; border-top:1px solid #e6e6e2; }
  .legend .ic { font-size:32px; line-height:1; flex:none; width:40px; text-align:center; }
  .legend .ic img { width:40px; height:40px; object-fit:cover; border-radius:6px; display:block; }
  .legend .tn { font-weight:900; font-size:20px; line-height:1.15; }
  .legend .td { font-size:16px; font-weight:600; color:#3a3a36; line-height:1.3; margin-top:2px; }
  .legend .lnote { font-size:15px; color:var(--mute); border-top:1px solid #e6e6e2; padding-top:8px; }
  @media (max-width: 1000px) {   /* tela estreita: tabuleiro em cima, as duas legendas embaixo */
    .stage { flex-wrap:wrap; gap:12px; }
    .stage .wrap { flex:0 0 100%; width:min(100%, 72vh); max-width:min(100%, 72vh); order:1; }
    #legL, #legR { order:2; flex:1 1 260px; max-width:420px; }
  }
  /* ordem de jogada */
  /* discreta: uma linha pequena e cinza, só quem joga agora fica com a cor dele */
  #order { display:none; justify-content:center; align-items:baseline; flex-wrap:wrap; gap:2px 6px;
           margin:0 0 6px; font-size:15px; font-weight:600; color:var(--mute); }
  #order.show { display:flex; }
  #order .ch { color:var(--mute) !important; }
  #order .ch.now { font-weight:800; }
  #order .ch small { font-size:13px; }
  #order .ar { opacity:.6; }
  #status { text-align:center; color:var(--mute); margin:16px 0 6px; min-height:34px;
            font-weight:900; font-size:clamp(24px, 6vw, 32px); line-height:1.2; }
  #status.me { color:var(--ink); }
  #note { text-align:center; color:var(--ink); min-height:26px; margin-bottom:6px; font-size:20px; font-weight:700; }
  #timer { display:none; width:max-content; margin:0 auto 10px; padding:6px 20px; border-radius:24px;
           background:#c0392b; color:#fff; font-weight:900; font-size:clamp(24px, 6vw, 32px); font-variant-numeric:tabular-nums; }
  #timer.show { display:block; animation: blink 2s infinite; }   /* pisca a cada 2 segundos */
  #timer.show.wait { animation:none; opacity:.6; }                 /* esperando a tela da armadilha sumir */
  @keyframes blink { 0%,45% { background:#c0392b; transform:scale(1); }
                     50%,95% { background:#ffd45c; color:#222; transform:scale(1.08); } }
  .blocked { stroke:#d9534f; stroke-width:4; stroke-dasharray:6 7; stroke-linecap:round; opacity:.85; pointer-events:none; }
  svg { width:min(100%, 72vh); height:auto; margin:0 auto; display:block; touch-action:manipulation; user-select:none; }
  .hit { stroke:transparent; stroke-width:22; stroke-linecap:round; cursor:pointer; }
  .hit:hover + .ghost { stroke:#c9c9c5; }
  .ghost { stroke:transparent; stroke-width:4; stroke-linecap:round; pointer-events:none; }
  .ln { stroke:#333; stroke-width:4.5; stroke-linecap:round; }
  .wrap { position:relative; width:min(100%, 72vh); margin:0 auto; }
  .wrap svg { width:100%; }
  .shake { animation: shake .55s; }
  @keyframes shake { 0%,100%{transform:translate(0)} 15%{transform:translate(-9px,4px) rotate(-1deg)}
    30%{transform:translate(8px,-5px) rotate(1deg)} 45%{transform:translate(-7px,-3px)}
    60%{transform:translate(6px,5px)} 75%{transform:translate(-3px,2px)} }
  .trapbox { font-size:34px; text-anchor:middle; dominant-baseline:central; pointer-events:none; }
  .ov { position:absolute; inset:0; display:none; flex-direction:column; align-items:center;
        justify-content:safe center; text-align:center; padding:4%; border-radius:12px; z-index:5; overflow:auto; }
  .ov.show { display:flex; }
  #trap { background:rgba(30,18,6,.93); color:#fff; animation: pop .35s ease-out; }
  #trap .big { font-size:clamp(40px, 12vw, 120px); line-height:1; animation: snap .6s ease-out; }
  #trap .t1 { font-size:clamp(24px, 6.6vw, 52px); font-weight:900; line-height:1.1; margin:8px 0 8px;
              color:#ffd45c; text-shadow:0 3px 0 #000; }
  #trap .t2 { font-size:clamp(17px, 4.5vw, 28px); font-weight:700; line-height:1.3; max-width:560px; }
  #trap .pic { display:none; width:auto; max-width:90%; max-height:48%; min-height:0; border-radius:12px;
               border:4px solid #ffd45c; box-shadow:0 6px 24px rgba(0,0,0,.6); animation: snap .6s ease-out; flex:none; }
  #trap.petista .pic { display:block; }
  #trap.petista .big:empty { display:none; }
  #trap .hint { font-size:15px; opacity:.7; margin-top:10px; }
  @keyframes pop { from{opacity:0; transform:scale(.85)} to{opacity:1; transform:scale(1)} }
  @keyframes snap { 0%{transform:scale(.2) rotate(-30deg)} 60%{transform:scale(1.25) rotate(8deg)} 100%{transform:scale(1)} }
  #win { background:radial-gradient(circle at 50% 40%, #2b2b2b, #0d0d0d); color:#fff; overflow:hidden; }
  #win .crown { font-size:clamp(44px, 12vw, 120px); line-height:1; animation: snap .8s ease-out; }
  #win .w1 { font-size:clamp(30px, 9vw, 68px); font-weight:900; line-height:1.05; margin:10px 0;
             text-transform:uppercase; color:#ffd45c; text-shadow:0 3px 0 #8a5d00; }
  #win .w2 { font-size:clamp(20px, 5vw, 30px); font-weight:800; margin-top:6px; color:#fff; }
  #win .w3 { font-size:clamp(17px, 4vw, 22px); color:#ddd; margin-top:10px; font-style:italic; }
  #win button { margin-top:18px; background:#ffd45c; border:0; color:#222; font-weight:800; padding:10px 22px; }
  #win > *:not(.confetti) { position:relative; z-index:1; }
  .confetti { position:absolute; top:-20px; width:9px; height:14px; animation: fall linear forwards; }
  @keyframes fall { to { transform: translateY(110vh) rotate(720deg); } }
  .foot { display:flex; gap:12px; justify-content:center; align-items:center;
          margin-top:18px; color:var(--mute); flex-wrap:wrap; font-size:18px; }
  button, select, input { font:inherit; color:var(--ink); background:#fff;
          border:2px solid #ccc; border-radius:8px; padding:8px 14px; }
  button { cursor:pointer; font-weight:800; }
  button:hover { border-color:#999; }
  input { width:180px; }
  /* campo do nome em destaque, logo abaixo do pódio */
  #namebox { display:none; flex-wrap:wrap; justify-content:center; align-items:center; gap:8px;
             max-width:600px; margin:12px auto 0; padding:10px 14px; border-radius:12px;
             background:#fffbea; border:3px solid #e6b400; }
  #namebox.show { display:flex; }
  #namebox label { font-weight:900; font-size:22px; }
  #namebox input { width:min(240px, 100%); font-size:22px; font-weight:800; border:3px solid #e6b400; }
  #namebox input:focus { outline:none; border-color:var(--ink); }
  #namebox button { background:#e6b400; border-color:#e6b400; color:#222; }
  #nameok { color:#3f8a46; font-weight:900; }
  #namehint { flex-basis:100%; text-align:center; font-size:16px; color:#7a5c00; font-weight:700; }
  #namebox.empty { animation: callout 1.6s ease-in-out infinite; }
  @keyframes callout { 50% { box-shadow:0 0 0 6px rgba(230,180,0,.35); } }
  #namebox.done { background:#fff; border-color:#ddd; padding:6px 12px; }   /* já tem nome: fica discreto */
  #namebox.done label { font-size:18px; color:var(--mute); }
  #namebox.done input { font-size:18px; border-color:#ccc; }
  #namebox.done button { background:#fff; border-color:#ccc; }
  #namebox.done #namehint { display:none; }
  a { color:var(--mute); cursor:pointer; text-decoration:underline; }
  .notice { display:none; max-width:600px; margin:12px auto 0; padding:14px 18px; border-radius:12px;
            background:#fff; border:2px solid #ddd; text-align:center; font-size:20px; }
  .notice.show { display:block; }
  .notice b { font-size:22px; }
  #lobby { border-color:#e2b27a; background:#fff6e8; }
  #lobby b { display:block; margin-bottom:6px; }
  #lobby button { margin-top:10px; }
  #reqs { border-color:#8fb0d8; background:#eef4fc; }
  #reqs .rq { display:flex; align-items:center; gap:10px; justify-content:center; margin:6px 0; flex-wrap:wrap; }
  #reqs .ok { background:var(--p1); border-color:var(--p1); color:#fff; }
  #setup { border-color:#8fb0d8; }
  #setup .row { display:flex; gap:16px; justify-content:center; flex-wrap:wrap; margin:12px 0; }
  #setup label { display:flex; flex-direction:column; gap:4px; color:var(--mute); font-size:16px; }
  #setupinfo { color:var(--mute); margin-bottom:12px; }
  #start { background:var(--p1); border-color:var(--p1); color:#fff; font-size:24px; padding:12px 28px; }
  #start:disabled { opacity:.45; cursor:default; }
  #waitov { background:rgba(245,245,243,.95); color:var(--ink); }
  #waitov .big { font-size:clamp(40px, 11vw, 90px); line-height:1; }
  #waitov .w1 { font-size:clamp(26px, 7.5vw, 56px); font-weight:900; line-height:1.05; letter-spacing:1px; margin:12px 0 10px; }
  #waitov .w2 { font-size:clamp(17px, 4.5vw, 28px); font-weight:700; }
  #waitov .w3 { font-size:clamp(17px, 4vw, 22px); color:var(--mute); margin-top:10px; }
  #away { background:rgba(20,20,20,.94); color:#fff; }
  #away .big { font-size:clamp(40px, 12vw, 110px); line-height:1; }
  #away .a1 { font-size:clamp(24px, 6.6vw, 52px); font-weight:900; line-height:1.1; margin:8px 0 8px; color:#ffd45c; }
  #away .a2 { font-size:clamp(17px, 4.5vw, 28px); font-weight:700; line-height:1.3; max-width:560px; }
  #away button { margin-top:18px; background:#ffd45c; border:0; color:#222; padding:10px 22px; }
</style>
</head>
<body>
<main>
  <div class="bar" id="podium"></div>
  <div id="namebox">
    <label for="name">✏️ Seu nome:</label>
    <input id="name" placeholder="Digite aqui" maxlength="20" autocomplete="off">
    <button id="namesave">Salvar</button>
    <span id="nameok"></span>
    <div id="namehint">Coloque seu nome para os outros saberem quem é você!</div>
  </div>
  <div class="notice" id="lobby"><b>Você foi removido pelo host.</b>
    <span id="lobbytxt">Você está no lobby, assistindo à partida.</span><br>
    <button id="ask">Pedir para entrar</button></div>
  <div class="notice" id="reqs"></div>
  <div class="notice" id="setup">
    <b>Configurações da partida</b>
    <div class="row">
      <label>Tabuleiro
        <select id="size">
          <option value="3">3×3</option><option value="4">4×4</option>
          <option value="5" selected>5×5</option><option value="6">6×6</option>
          <option value="7">7×7</option><option value="8">8×8</option>
          <option value="9">9×9</option><option value="10">10×10</option>
          <option value="11">11×11</option><option value="12">12×12</option>
          <option value="13">13×13</option><option value="14">14×14</option>
          <option value="15">15×15</option>
        </select></label>
      <label>Dificuldade
        <select id="level" title="quanto mais difícil, mais armadilhas">
          <option value="facil">Fácil (poucas armadilhas)</option>
          <option value="medio" selected>Médio</option>
          <option value="dificil">Difícil (muitas armadilhas)</option>
        </select></label>
    </div>
    <div id="setupinfo"></div>
    <button id="start">Iniciar partida</button>
  </div>
  <div id="status">Conectando…</div>
  <div id="order"></div>
  <div id="note"></div>
  <div id="timer"></div>
  <div class="stage">
  <aside class="legend" id="legL"><h3>Armadilhas</h3><div class="list"></div></aside>
  <div class="wrap" id="wrap">
    <div class="ov" id="waitov"><div class="big">⏳</div><div class="w1">AGUARDANDO JOGADORES</div>
      <div class="w2">O host está configurando a partida.</div><div class="w3"></div></div>
    <div class="ov" id="away"><div class="big">🚪</div><div class="a1"></div><div class="a2"></div>
      <button id="reload">Recarregar</button></div>
    <svg id="board"></svg>
    <div class="ov" id="trap"><img class="pic" src="/petista.jpg" alt="Olha o petista!"><div class="big"></div><div class="t1"></div><div class="t2"></div></div>
    <div class="ov" id="win"><div class="crown">🏆</div><div class="w1"></div><div class="w2"></div><div class="w3"></div>
      <button id="closewin">ver tabuleiro</button></div>
  </div>
  <aside class="legend" id="legR"><h3>Armadilhas</h3><div class="list"></div>
    <div class="lnote">Elas ficam escondidas nos quadrados. Quem fechar o quadrado cai nela.</div></aside>
  </div>
  <div class="foot">
    <span id="you"></span>
    <button id="reset">Nova partida</button>
    <span id="lvl"></span>
  </div>
  <div class="foot"><button id="leave">Sair</button><span id="adm"></span><span>· v4 jogadores</span></div>
</main>
<script>
const $ = id => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const GAP = 60, PAD = 16;
const BUILD = "__BUILD__";   // versão da página; se o servidor reiniciar, recarrega
let token = "", seat = 0, ver = -1, S = null;
let lastEvent = null, winHidden = false;
let admin = false;      // este navegador é o host (computador do servidor)
let kicked = false;     // foi removido pelo host (está no lobby)
let watching = false;   // não pegar lugar sozinho (saiu, foi removido ou host ausente)
let requestId = "";     // pedido de entrada aguardando o host
let denied = false;     // host recusou o último pedido
let hostGone = false;   // host saiu: precisa recarregar a página

const LEVEL_NAMES = { facil: "Fácil", medio: "Médio", dificil: "Difícil" };

// cada tipo de armadilha: ícone, título da tela, explicação ({n} = quem caiu, {s} = pontos roubados),
// nome e resumo para a legenda ao lado do tabuleiro
const TRAPS = {
  relogio:      ["⏱️", "BOMBA-RELÓGIO!", "{n} fica com o ponto. Na próxima vez, vai ter só 10 segundos para jogar!",
                 "Bomba-relógio", "Fica com o ponto, mas na próxima vez tem só 10 segundos para jogar. Se demorar, perde a vez."],
  gelo:         ["🧊", "CONGELADO!", "{n} fica com o ponto, mas congelou: a vez acaba agora. Só joga de novo na próxima rodada.",
                 "Congelado", "Fica com o ponto, mas a vez acaba na hora. Só joga de novo na próxima rodada."],
  dedofraco:    ["👆", "DEDO FRACO!", "{n} não clicou forte: a linha não marcou, ficou sem o ponto e a vez passou.",
                 "Dedo fraco", "Não clicou forte: a linha não é marcada, não ganha o ponto e a vez passa."],
  dedoquebrado: ["🤕", "DEDO QUEBRADO!", "{n} fica com o ponto, mas precisa fazer mais 1 linha SEM fechar quadrado. As proibidas estão tracejadas em vermelho.",
                 "Dedo quebrado", "Fica com o ponto e faz mais 1 linha sem fechar quadrado. As linhas proibidas ficam tracejadas em vermelho."],
  petista:      ["🦹", "OLHA O PETISTA!", "{n} fechou o quadrado, mas o petista roubou {s} ponto(s)!",
                 "Olha o petista!", "Fica com o ponto, mas o petista rouba 3 pontos do jogador."],
};
const trapInfo = k => TRAPS[k] || TRAPS.gelo;

// legenda das armadilhas: 3 do lado esquerdo do tabuleiro, 2 do lado direito
Object.keys(TRAPS).forEach((k, i) => {
  const [ic, , , nm, desc] = TRAPS[k], row = document.createElement("div");
  row.className = "tr";
  row.innerHTML = '<div class="ic"></div><div><div class="tn"></div><div class="td"></div></div>';
  if (k === "petista") row.querySelector(".ic").innerHTML = '<img src="/petista.jpg" alt="">';
  else row.querySelector(".ic").textContent = ic;
  row.querySelector(".tn").textContent = nm;
  row.querySelector(".td").textContent = desc;
  document.querySelector((i < 3 ? "#legL" : "#legR") + " .list").appendChild(row);
});

// pódio: uma coluna por lugar (a ordem e a altura mudam com a pontuação)
for (const k of [1, 2, 3, 4]) {
  const p = document.createElement("div");
  p.className = "p"; p.id = "p" + k;
  p.innerHTML = '<div class="tag">VEZ</div><div class="md"></div>' +
    '<div class="who"><div><span class="nm"></span><span class="yo">(você)</span></div>' +
    '<button class="kick" title="remover jogador">✕</button></div>' +
    '<div class="step" style="background:var(--p' + k + ')"><span class="sc"></span></div>';
  $("podium").appendChild(p);
}
const MEDALS = ["🥇", "🥈", "🥉", "4º"];
const STEP_H = [120, 88, 64, 46];   // altura do degrau por colocação (px)

try { token = localStorage.getItem("pontos_token") || ""; } catch (e) {}
function saveToken() { try { localStorage.setItem("pontos_token", token); } catch (e) {} }

// jogo online: o host abre o link uma vez com ?host=CHAVE; o navegador guarda e tira a chave da barra
let hostKey = "";
try {
  const q = new URLSearchParams(location.search).get("host");
  if (q !== null) { localStorage.setItem("pontos_host", q); history.replaceState(null, "", location.pathname); }
  hostKey = localStorage.getItem("pontos_host") || "";
} catch (e) {}

async function post(path, data) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Host-Key": encodeURIComponent(hostKey) },
                                body: JSON.stringify(Object.assign({ token }, data || {})) });
  return r.json();
}

async function join() {
  const r = await post("/join");
  token = r.token; seat = r.seat; admin = !!r.admin; saveToken();
  if (r.host_away) { hostGone = true; watching = true; }
  kicked = !!r.kicked;
  requestId = r.request || "";
  if (kicked) watching = true;
  if (seat) { watching = false; denied = false; }
}

// host saiu: esquece o lugar; só volta recarregando a página
function hostLeft() {
  hostGone = true; watching = true; kicked = false; requestId = "";
  token = ""; seat = 0; saveToken();
}

function nameOf(n) {
  return (S && S.names[n]) || ("Jogador " + n);
}

function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}

function render() {
  const g = S.game, n = g.size;
  // na morte súbita só os empatados jogam
  const active = [1, 2, 3, 4].filter(k => S.seats[k] && (!g.players || g.players.includes(k)));
  const ready = active.length >= 2 && g.started;   // partida rolando
  const myTurn = seat && seat === g.turn && !g.over && ready;

  // pódio: mostra quem está sentado (e quem já pontuou e saiu)
  const shown = [];
  for (const k of [1, 2, 3, 4]) {
    const box = $("p" + k);
    box.style.opacity = S.seats[k] ? 1 : 0.45;
    // partida em andamento: lugar vazio não interessa (ninguém pode entrar)
    const visible = (S.seats[k] || !g.started || g.score[k - 1] > 0) && (!g.players || g.players.includes(k));
    box.style.display = visible ? "" : "none";
    if (visible) shown.push(k);
    box.querySelector(".nm").textContent = S.seats[k] ? nameOf(k) : "Livre";
    box.querySelector(".yo").style.display = seat === k ? "" : "none";
    box.querySelector(".sc").textContent = g.score[k - 1];
    box.classList.toggle("on", !g.over && ready && g.turn === k);
    box.classList.toggle("can-kick", admin && S.seats[k] && seat !== k);
  }
  // ordena por pontos; empate fica com a mesma colocação
  const byScore = shown.slice().sort((a, b) => g.score[b - 1] - g.score[a - 1] || a - b);
  const POS = [2, 1, 3, 4];   // posição na tela: 1º no meio, 2º à esquerda, 3º à direita, 4º no canto
  const scale = window.innerWidth < 560 ? 0.7 : 1;
  byScore.forEach((k, i) => {
    const box = $("p" + k), sc = g.score[k - 1];
    const place = byScore.filter(o => g.score[o - 1] > sc).length;   // 0 = primeiro
    box.style.order = POS[i];
    box.querySelector(".step").style.height = Math.round(STEP_H[place] * scale) + "px";
    box.querySelector(".md").textContent = g.started && (sc > 0 || g.over) ? MEDALS[place] : "";
  });

  // status
  const st = $("status");
  if (!g.started) st.textContent = admin
      ? "Escolha as configurações e clique em Iniciar partida"
      : "Aguardando jogadores…";
  else if (!ready) st.textContent = "Jogadores insuficientes — o host pode começar uma nova partida";
  else if (g.over) {
    const win = g.winners && g.winners.length ? g.winners : [];
    st.textContent = win.length > 1 ? "Empate entre " + win.map(nameOf).join(" e ") + "!"
      : win.length ? nameOf(win[0]) + (g.tiebreak ? " venceu no desempate!" : " venceu!") : "Fim de jogo";
  } else if (myTurn) st.textContent = !g.forced ? "Sua vez"
      : "Sua vez — dedo quebrado: faça mais " + g.forced + " linha SEM fechar quadrado";
  else if (seat) st.textContent = "Vez de " + nameOf(g.turn) + (g.forced ? " (dedo quebrado)" : "");
  else st.textContent = "Assistindo — vez de " + nameOf(g.turn);
  if (g.tiebreak && ready && !g.over) st.textContent = "⚔️ Morte súbita — " + st.textContent;

  // ordem de jogada: quem joga agora, quem é o próximo e os demais
  const ord = $("order");
  ord.classList.toggle("show", ready && !g.over);
  ord.innerHTML = "";
  if (ready && !g.over) {
    const i0 = Math.max(0, active.indexOf(g.turn));
    const seq = active.slice(i0).concat(active.slice(0, i0));
    const lb = document.createElement("span");
    lb.className = "lb"; lb.textContent = "Ordem:";
    ord.appendChild(lb);
    seq.forEach((k, i) => {
      if (i) { const ar = document.createElement("span"); ar.className = "ar"; ar.textContent = "➜"; ord.appendChild(ar); }
      const ch = document.createElement("span");
      ch.className = "ch" + (i === 0 ? " now" : i === 1 ? " nx" : "");
      ch.textContent = nameOf(k) + (seat === k ? " (você)" : "");
      if (i === 0) ch.style.setProperty("color", "var(--p" + k + ")", "important");
      if (i === 1) { const sm = document.createElement("small"); sm.textContent = " (próximo)"; ch.appendChild(sm); }
      ord.appendChild(ch);
    });
  }
  // aviso da última armadilha/pulo de vez e cronômetro do relógio
  $("note").textContent = g.started && !g.over ? (g.note || "") : "";
  deadline = g.time_left != null && g.started && !g.over ? Date.now() + g.time_left * 1000 : null;
  tick();
  st.classList.toggle("me", !!myTurn);
  st.style.color = ready && !g.over ? "var(--p" + g.turn + ")" : "";   // cor de quem joga
  $("you").textContent = seat ? "" : kicked ? "(no lobby)"
    : g.started ? "(espectador — partida em andamento, entre na próxima)" : "(espectador)";

  // antes de começar: host configura, os demais aguardam
  const cfg = "Tabuleiro " + n + "×" + n + " · Dificuldade " + (LEVEL_NAMES[g.level] || "Médio");
  const pl = active.length + (active.length === 1 ? " jogador" : " jogadores") + " na sala";
  $("setup").classList.toggle("show", admin && !g.started && !S.host_away);
  $("setupinfo").textContent = pl + (active.length < 2 ? " — precisa de pelo menos 2 para iniciar" : "");
  $("start").disabled = active.length < 2;
  $("waitov").classList.toggle("show", !g.started && !admin && !hostGone);
  $("waitov").querySelector(".w3").textContent = cfg + " · " + pl;
  $("leave").style.display = (seat || admin) && !(admin && S.host_away) ? "" : "none";
  $("adm").textContent = admin ? "· você é o host" : "";

  // lobby de quem foi removido
  $("lobby").classList.toggle("show", kicked && !hostGone);
  $("ask").style.display = requestId ? "none" : "";
  $("lobbytxt").textContent = requestId ? "Pedido enviado. Aguardando o host aprovar…"
    : denied ? "O host recusou seu pedido. Você pode pedir de novo."
    : "Você está no lobby, assistindo à partida.";

  // pedidos de entrada (só o host vê)
  const reqs = $("reqs"), list = admin ? S.requests : [];
  reqs.classList.toggle("show", list.length > 0);
  reqs.innerHTML = "";
  for (const rq of list) {
    const row = document.createElement("div");
    row.className = "rq";
    const who = document.createElement("span");
    who.textContent = rq.name + " quer entrar no jogo";
    const ok = document.createElement("button");
    ok.className = "ok"; ok.textContent = "Aprovar";
    ok.onclick = async () => { const r = await post("/approve", { id: rq.id }); if (r.error) alert(r.error); };
    const no = document.createElement("button");
    no.textContent = "Recusar";
    no.onclick = () => post("/deny", { id: rq.id });
    row.append(who, ok, no);
    reqs.appendChild(row);
  }

  // host ausente
  const away = $("away");
  if (admin && S.host_away) {
    away.querySelector(".a1").textContent = "Você saiu da sala";
    away.querySelector(".a2").textContent = "Todos os jogadores foram removidos. Recarregue a página para abrir a sala de novo.";
  } else if (hostGone) {
    away.querySelector(".a1").textContent = S.host_away ? "O HOST está ausente" : "O host voltou!";
    away.querySelector(".a2").textContent = S.host_away
      ? "Todos foram removidos da partida. Quando o host voltar, recarregue este link no mesmo navegador para entrar."
      : "Recarregue a página para entrar no jogo.";
  }
  away.classList.toggle("show", (admin && S.host_away) || hostGone);

  // tabuleiro
  const svg = $("board"), W = n * GAP + PAD * 2;
  svg.setAttribute("viewBox", `0 0 ${W} ${W}`);
  svg.innerHTML = "";
  const X = c => PAD + c * GAP, Y = r => PAD + r * GAP;
  const color = p => "var(--p" + p + ")";

  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {
    const o = g.boxes[r][c];
    if (o) el("rect", { x: X(c) + 3, y: Y(r) + 3, width: GAP - 6, height: GAP - 6, rx: 4,
                        fill: o === -1 ? "#bdbdb8" : color(o), "fill-opacity": 0.28 }, svg);   // -1 = de quem saiu
  }

  // casca: linhas que fechariam quadrado ficam bloqueadas (tracejado claro)
  const boxDone = (br, bc) => g.h[br][bc] && g.h[br + 1][bc] && g.v[br][bc] && g.v[br][bc + 1];
  function wouldClose(kind, r, c) {
    const L = kind === "h" ? g.h : g.v;
    L[r][c] = 1;
    const cand = kind === "h" ? [[r - 1, c], [r, c]] : [[r, c - 1], [r, c]];
    const res = cand.some(([br, bc]) => br >= 0 && bc >= 0 && br < n && bc < n && !g.boxes[br][bc] && boxDone(br, bc));
    L[r][c] = 0;
    return res;
  }

  function line(kind, r, c, x1, y1, x2, y2) {
    const drawn = kind === "h" ? g.h[r][c] : g.v[r][c];
    if (drawn) {
      el("line", { x1, y1, x2, y2, class: "ln" }, svg);
    } else if (g.started && !g.over && g.safe && g.forced && wouldClose(kind, r, c)) {
      // visível para todos: quem está jogando e quem está olhando
      el("line", { x1, y1, x2, y2, class: "blocked" }, svg);
    } else if (myTurn) {
      const hit = el("line", { x1, y1, x2, y2, class: "hit" }, svg);
      el("line", { x1, y1, x2, y2, class: "ghost" }, svg);
      hit.addEventListener("click", () => move(kind, r, c));
    }
  }
  for (let r = 0; r <= n; r++) for (let c = 0; c < n; c++)
    line("h", r, c, X(c), Y(r), X(c + 1), Y(r));
  for (let r = 0; r < n; r++) for (let c = 0; c <= n; c++)
    line("v", r, c, X(c), Y(r), X(c), Y(r + 1));

  for (let r = 0; r <= n; r++) for (let c = 0; c <= n; c++)
    el("circle", { cx: X(c), cy: Y(r), r: 4.5, fill: "var(--dot)" }, svg);

  for (const [r, c, kind] of g.trapped || [])
    if (kind === "petista")   // a foto do petista dentro do quadrado
      el("image", { href: "/petista.jpg", x: X(c) + 5, y: Y(r) + 5, width: GAP - 10, height: GAP - 10,
                    preserveAspectRatio: "xMidYMid slice", "clip-path": "inset(0 round 6px)" }, svg);
    else
      el("text", { x: X(c) + GAP / 2, y: Y(r) + GAP / 2, class: "trapbox" }, svg).textContent = trapInfo(kind)[0];

  // tela de vitória cobrindo o tabuleiro
  if (g.over && g.winners && g.winners.length && !winHidden) showWin(g);
  else $("win").classList.remove("show");

  if (document.activeElement !== $("name")) $("name").value = seat ? (S.names[seat] || "") : "";
  // campo do nome: chamativo até a pessoa colocar o nome, depois fica discreto
  const hasName = !!(seat && S.names[seat]);
  $("namebox").classList.toggle("show", !!seat);
  $("namebox").classList.toggle("empty", !!seat && !hasName);
  $("namebox").classList.toggle("done", hasName);
  // novo jogo e tamanho: só o host vê
  $("reset").style.display = admin && g.started ? "" : "none";   // "Nova partida": volta para a configuração
  if (document.activeElement !== $("size")) $("size").value = String(n);
  if (document.activeElement !== $("level")) $("level").value = g.level || "medio";
  // os demais só veem a dificuldade da partida
  $("lvl").textContent = admin ? "" : "Dificuldade: " + (LEVEL_NAMES[g.level] || "Médio");
}

function others(win) {
  return [1, 2, 3, 4].filter(k => (S.seats[k] || S.game.score[k - 1]) && !win.includes(k)).map(nameOf);
}

function showWin(g) {
  const win = g.winners, ov = $("win");
  const losers = others(win);
  if (win.length > 1) {
    ov.querySelector(".w1").textContent = "Empate entre " + win.map(nameOf).join(" e ") + "!";
    ov.querySelector(".w2").textContent = "Ninguém venceu. Todos perdedores, mocinhas e covardes sem ideal.";
  } else if (seat === win[0]) {
    ov.querySelector(".w1").textContent = "Você venceu, vencedor!";
    ov.querySelector(".w2").textContent = losers.length
      ? losers.join(", ") + ": perdedores, mocinhas e covardes sem ideal."
      : "Os outros? Perdedores, mocinhas e covardes sem ideal.";
  } else {
    ov.querySelector(".w1").textContent = nameOf(win[0]) + " venceu!";
    ov.querySelector(".w2").textContent = seat
      ? "E você? Perdedor, mocinha e covarde sem ideal."
      : (losers.length ? losers.join(", ") + ": perdedores, mocinhas e covardes sem ideal." : "");
  }
  const best = Math.max(...g.score);
  ov.querySelector(".w3").textContent = g.win_reason ||   // desempate: explica como foi decidido
    (best + (best === 1 ? " ponto" : " pontos") +
     (g.boxes.some(row => row.includes(0)) ? " — vitória garantida, nem precisou terminar." : "."));
  ov.classList.add("show");
}

function confetti() {
  const ov = $("win"), cols = ["#ffd45c", "#5b7fae", "#c27a57", "#6a9a6e", "#9a6fa3", "#fff"];
  for (let i = 0; i < 70; i++) {
    const d = document.createElement("div");
    d.className = "confetti";
    d.style.left = Math.random() * 100 + "%";
    d.style.background = cols[i % cols.length];
    d.style.animationDuration = 1.8 + Math.random() * 2 + "s";
    d.style.animationDelay = Math.random() * .8 + "s";
    ov.appendChild(d);
    setTimeout(() => d.remove(), 5000);
  }
}

// cronômetro do relógio (o servidor decide; aqui só mostra a contagem)
let deadline = null;
function tick() {
  const t = $("timer");
  if (deadline === null) { t.classList.remove("show"); return; }
  const s = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
  const mine = S && seat && S.game.turn === seat;
  const max = S.game.clock_seconds || 10;
  const waiting = s > max;   // a tela da armadilha ainda está aberta: o relógio espera
  t.textContent = "💣 " + (mine ? "Você tem " : nameOf(S.game.turn) + " tem ") + Math.min(s, max) + "s";
  t.classList.add("show");
  t.classList.toggle("wait", waiting);
}
setInterval(tick, 200);

const TRAP_SHOW_MS = 5000;   // a tela da armadilha aparece e some sozinha (igual para todos)
let trapTimer = null;
function handleEvent() {
  const ev = S.game.event;
  const id = ev ? ev.id : 0;
  if (lastEvent === null) { lastEvent = id; return; }   // primeira carga: não anima
  if (id === lastEvent || !ev) { lastEvent = id; return; }
  lastEvent = id;
  if (ev.type === "trap") {
    // um traço pode fechar 2 quadrados com armadilha: mostra as duas
    const list = (ev.kinds || []).map(trapInfo);
    const who = seat === ev.seat ? "Você" : nameOf(ev.seat);
    const ov = $("trap");
    // petista: mostra a foto no lugar do ícone
    const pet = (ev.kinds || []).includes("petista");
    ov.classList.toggle("petista", pet);
    ov.querySelector(".big").textContent = list.filter(t => !pet || t !== TRAPS.petista).map(t => t[0]).join(" ");
    ov.querySelector(".t1").textContent = list.map(t => t[1]).join(" + ");
    ov.querySelector(".t2").textContent = list.map(t => t[2].replace("{n}", who).replace("{s}", ev.stolen || 0)).join(" ");
    ov.classList.remove("show"); void ov.offsetWidth; ov.classList.add("show");
    const w = $("wrap"); w.classList.remove("shake"); void w.offsetWidth; w.classList.add("shake");
    clearTimeout(trapTimer);
    trapTimer = setTimeout(() => ov.classList.remove("show"), TRAP_SHOW_MS);
  } else if (ev.type === "tiebreak") {
    // empate: anuncia a morte súbita para todos
    const ov = $("trap"), names = (ev.players || []).map(k => seat === k ? "Você" : nameOf(k));
    const pl = (ev.players || []).includes(seat);
    ov.classList.remove("petista");
    ov.querySelector(".big").textContent = "⚔️";
    ov.querySelector(".t1").textContent = "MORTE SÚBITA!";
    ov.querySelector(".t2").textContent = names.join(" e ") + " empataram com " + ev.score +
      (ev.score === 1 ? " ponto. " : " pontos. ") + "Agora é um tabuleiro 3×3 só entre " +
      (pl ? "vocês" : "eles") + ": quem fizer mais pontos ganha.";
    ov.classList.remove("show"); void ov.offsetWidth; ov.classList.add("show");
    $("win").classList.remove("show");
    clearTimeout(trapTimer);
    trapTimer = setTimeout(() => ov.classList.remove("show"), TRAP_SHOW_MS);
  } else if (ev.type === "win") {
    winHidden = false;
    $("trap").classList.remove("show");
    render();
    confetti();
  }
}

$("closewin").onclick = () => { winHidden = true; $("win").classList.remove("show"); };

async function move(kind, r, c) {
  const res = await post("/move", { kind, r, c });
  if (res.error === "Você está só assistindo.") await join();
}

// "Nova partida": encerra a atual e volta para a tela de configuração (novos jogadores podem entrar)
$("reset").onclick = () => {
  if (S && !S.game.over && !confirm("Encerrar a partida atual e voltar para a configuração?")) return;
  post("/reset", { size: +$("size").value, level: $("level").value });
};
// configurações: valem na hora (os jogadores veem o tamanho e a dificuldade escolhidos)
$("size").onchange = $("level").onchange = () =>
  post("/reset", { size: +$("size").value, level: $("level").value });
$("start").onclick = async () => {
  const r = await post("/start");
  if (r.error) alert(r.error);
};
let okTimer = null;
async function saveName() {
  await post("/name", { name: $("name").value });
  $("nameok").textContent = "✓ salvo";
  clearTimeout(okTimer);
  okTimer = setTimeout(() => $("nameok").textContent = "", 2500);
}
$("name").addEventListener("change", saveName);
$("name").addEventListener("keydown", e => { if (e.key === "Enter") $("name").blur(); });
$("namesave").onclick = () => $("name").blur();   // sair do campo dispara o "change" (salva)
$("leave").onclick = async () => {
  const msg = admin ? "Sair como host? Todos os jogadores serão removidos da partida."
                    : "Sair do jogo? Seus pontos deixam de contar.";
  if (!confirm(msg)) return;
  watching = true;
  await post("/leave"); token = ""; seat = 0; saveToken();
  ver = -1;
};
$("ask").onclick = async () => {
  const r = await post("/request");
  if (r.request) { requestId = r.request; denied = false; if (S) render(); }
};
$("reload").onclick = () => location.reload();
for (const k of [1, 2, 3, 4]) $("p" + k).querySelector(".kick").onclick = () => {
  if (confirm("Remover " + nameOf(k) + " do jogo?")) post("/kick", { seat: k });
};

async function loop() {
  for (;;) {
    try {
      const r = await fetch("/state?v=" + ver + "&t=" + encodeURIComponent(token), { cache: "no-store" });
      S = await r.json();
      // página antiga aberta de antes do servidor reiniciar: pega o código novo
      if (S.build !== BUILD) { location.reload(); return; }
      ver = S.version;
      if (S.host_away && !admin) { if (!hostGone) hostLeft(); }
      // pedido de entrada respondido pelo host (aprovado ou recusado)
      else if (kicked && requestId && !S.requests.some(q => q.id === requestId)) {
        await join();
        if (!seat) denied = true;
      }
      // removido, saiu, ou servidor reiniciado: confere com o servidor
      else if (token && seat && !S.seats[seat]) await join();
      else if (!seat && !watching && [1, 2, 3, 4].some(k => !S.seats[k])) await join();
      if (!S.game.over) winHidden = false;
      render();
      handleEvent();
    } catch (e) {
      $("status").textContent = "Sem conexão com o jogo, tentando de novo…";
      await new Promise(ok => setTimeout(ok, 1500));
    }
  }
}

// ao abrir/recarregar (F5) tenta entrar; quem foi removido volta para o lobby
join().catch(() => {}).finally(loop);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    class Server(ThreadingHTTPServer):
        allow_reuse_address = not sys.platform.startswith("win")

        def server_bind(self):
            if sys.platform.startswith("win"):
                # impede que outro jogo (versão antiga) use a mesma porta ao mesmo tempo
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    try:
        server = Server(("0.0.0.0", PORT), Handler)
    except OSError:
        print(f"A porta {PORT} já está em uso — provavelmente um jogo antigo ainda está aberto.")
        print(f"Feche-o ou rode em outra porta:  python {sys.argv[0]} 9000")
        sys.exit(1)
    server.daemon_threads = True
    threading.Thread(target=clock_watch, daemon=True).start()   # cronômetro da armadilha relógio
    print("Jogo dos pontinhos rodando — VERSÃO 4 JOGADORES (com armadilhas).", flush=True)
    if ADMIN_KEY:
        print(f"Modo online na porta {PORT}: o host entra pelo link do site com ?host=<sua chave>.", flush=True)
    else:
        ip = lan_ip()
        print(f"  Você:        http://localhost:{PORT}")
        print(f"  Amigos:      http://{ip}:{PORT}   (até 3 outros jogadores)")
        print("Ctrl+C para encerrar.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
