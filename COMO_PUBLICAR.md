# Como colocar o Jogo dos Pontinhos na internet (Render, grátis)

Depois disso o jogo fica num link fixo, como `https://jogo-dos-pontinhos.onrender.com`,
que funciona para qualquer pessoa, de qualquer lugar, mesmo com o seu computador desligado.

## 1. Escolha sua chave de host
Invente uma senha só sua, com letras e números (ex.: `pontinhos2026valtinho`).
É ela que faz você ser o host. **Não mande essa chave para os outros jogadores.**

## 2. Coloque os arquivos no GitHub
1. Crie uma conta em https://github.com (se ainda não tiver).
2. Clique em **New repository**, dê um nome (ex.: `jogo-dos-pontinhos`) e clique em **Create repository**.
3. Clique em **uploading an existing file** e arraste estes 4 arquivos da pasta `Downloads\GG`:
   - `pontinhos4.py`
   - `petista.jpg`
   - `render.yaml`
   - `requirements.txt`
4. Clique em **Commit changes**.

## 3. Publique no Render
1. Crie uma conta em https://render.com (dá para entrar com a conta do GitHub).
2. Clique em **New +** → **Blueprint**.
3. Conecte sua conta do GitHub e escolha o repositório `jogo-dos-pontinhos`.
4. O Render vai pedir o valor de **ADMIN_KEY**: coloque a chave do passo 1.
5. Clique em **Apply** / **Deploy** e espere uns minutos até aparecer **Live**.
6. O link do jogo aparece no topo da página do serviço (termina com `.onrender.com`).

## 4. Jogando
- **Você (host):** abra o link uma vez com a chave no final:
  `https://SEU-LINK.onrender.com/?host=SUA_CHAVE`
  O navegador guarda a chave e ela some da barra de endereço. Nas próximas vezes, basta o link normal
  (no mesmo navegador). Em outro celular/computador, use o link com `?host=` de novo.
- **Amigos:** mandem só o link normal, **sem** o `?host=`:
  `https://SEU-LINK.onrender.com`

## Bom saber
- **Plano grátis dorme:** depois de 15 minutos sem ninguém jogando, o site "dorme".
  O primeiro acesso depois disso demora cerca de 1 minuto para abrir. Depois fica rápido.
- Quando o site dorme ou é atualizado, a partida em andamento é perdida (todos entram de novo).
- **Para atualizar o jogo:** no GitHub, envie o `pontinhos4.py` novo (Add file → Upload files).
  O Render publica a versão nova sozinho em poucos minutos, e os jogadores recarregam a página.
- **Trocar a chave de host:** no Render, abra o serviço → **Environment** → edite `ADMIN_KEY` → salve.
- O `jogar.bat` continua funcionando para jogar em casa, na rede Wi-Fi, como antes.
