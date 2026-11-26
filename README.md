# Voxa

Aplicação web para gravar ou enviar áudios e acompanhá-los com suas transcrições. A API também aceita uploads por chave pessoal. O frontend usa React e o backend FastAPI; os dados ficam em SQLite e os áudios em diretório persistente.

## Integração ChatGPT: limitação importante

A integração segue o fluxo de dispositivo e o endpoint privado de transcrição do [Quadern](https://github.com/aleixrodriala/quadern). **Não é uma API oficial oferecida para esse uso**: pode mudar, parar de funcionar ou contrariar os termos da OpenAI. O áudio é enviado à OpenAI, e o projeto não é afiliado à OpenAI. As credenciais de cada conta são criptografadas em repouso; a chave de criptografia deve ser protegida e mantida em backup separado dos dados. Perdê-la impede a leitura das conexões já armazenadas. Nunca a regenere sem planejar uma migração.

Áudios são convertidos com FFmpeg e divididos em blocos de até quatro minutos, abaixo do limite de corte relatado pelo Quadern. A divisão atual é por tempo fixo, não por silêncio; fronteiras podem afetar palavras. A funcionalidade exige testes com contas e áudios reais antes de ser considerada validada.

## Operação e segurança

- Em Kubernetes, somente modo OIDC é permitido. A interface passa por um proxy autenticado Keycloak; o backend valida assinatura, emissor, audiência, grupo e e-mail verificado. As identidades são separadas por emissor e subject.
- As únicas exceções à sessão OIDC no proxy são `POST /api/external/recordings` e `GET /api/external/recordings/{id}`. Ambas exigem chave Voxa válida no backend. Ele exige uma chave no cabeçalho `X-Voxa-Key` e a valida no backend. As demais rotas continuam protegidas pelo proxy e pelo backend.
- Chaves são exibidas uma única vez, guardadas como SHA-256, com prazo opcional e revogação. Proteja o tráfego com HTTPS e não coloque chaves em URLs, logs ou histórico de shell.
- Cada áudio pode ter expiração, desligada por padrão. A limpeza remove o arquivo e preserva o texto da transcrição e metadados; é feita no processo da aplicação, aproximadamente a cada minuto, após o processamento.
- Uploads são limitados a 256 MiB e a duração máxima aceita é de 8 horas. O processamento é serial, persistido como fila em SQLite e retomado após reinício. Falhas permanecem visíveis para nova tentativa.
- Use **uma única réplica e um único processo worker**, com volume persistente; o processamento e os locks não são distribuídos. Faça backup do volume e, separadamente, da chave de criptografia.
- Sessões de integração em andamento ficam apenas em memória e expiram após 15 minutos. Reinício exige começar a conexão novamente.

## API externa

Envie uma requisição `multipart/form-data` ao endpoint `POST /api/external/recordings`, com cabeçalho `X-Voxa-Key` e campo `file`. O campo opcional `delete_after_days` aceita de 1 a 3650. O retorno 202 contém o identificador; a gravação aparece na listagem da conta proprietária. A chave deve ser criada na interface autenticada. Para consultar somente a gravação criada por essa mesma chave, use `GET /api/external/recordings/{id}` com `X-Voxa-Key`; o resultado contém status, transcrição e erro. Gravações anteriores a essa função não são atribuídas retroativamente. Compartilhar uma chave permite a todos os seus portadores ler as gravações criadas com ela; prefira uma chave distinta por agente.

## Desenvolvimento e testes

Requisitos: Python, FFmpeg, Node.js e npm. O backend necessita de `VOXA_ENCRYPTION_KEY` no formato de chave Fernet; use um valor criado com `Fernet.generate_key()` e mantenha-o fora do Git. Em desenvolvimento, `VOXA_AUTH_MODE=local` aceita o cabeçalho de teste `X-Voxa-Test-User` com nomes de 2 a 32 caracteres. Esse modo não é autenticação de produção, não está disponível em Kubernetes e não deve ser exposto em rede.

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
npm ci
npm run build
.venv/bin/python -m unittest discover -s tests -v
```

Para iniciar: configure `VOXA_ENCRYPTION_KEY`, `VOXA_AUTH_MODE` e, para produção, `VOXA_OIDC_ISSUER`, `VOXA_OIDC_AUDIENCE` e `VOXA_PUBLIC_ORIGIN`; então execute `uvicorn backend.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1`. O proxy deve encaminhar um ID token verificado no cabeçalho Authorization. Não exponha o backend diretamente sem a fronteira autenticada. Integração real, deploy e testes com navegador permanecem sujeitos a validação no ambiente de destino.
