"""Análise de vídeo pelo Gemini no Vertex: um clipe entra, um texto sai.

`POST /v1/video/analyze` — `router.py` recebe, `agent.py` pergunta ao modelo,
`schemas.py` é o contrato, `vertex_client.py` constrói o cliente.

⚠️ `vertex_client.py` NÃO É SÓ DAQUI: 6 módulos de IA o importam, e foi por
isso que ele sobreviveu ao Java. Apagar esta pasta por parecer "código de
vídeo órfão" quebra todos eles.

## O que havia antes, e por que não voltou

Até 2026-12 o vídeo era uma pipeline de quatro passos — `prepare-upload` →
PUT no S3 → `analyze` (202) → poll do job — orquestrada pelo `VideoController`
do Java, com a extração (Gemini) e o raciocínio (Bedrock Claude) em chamadas
separadas, atravessando DynamoDB entre uma e outra.

Nada daquilo era arquitetura escolhida; era **contorno de limite**: a Lambda
morria em 15 minutos, então o trabalho longo ia para uma fila com um worker
à parte, e o S3 existia porque o clipe não cabia no corpo da requisição.

O motor roda uvicorn, sem teto. O Java saiu. O worker já não estava na árvore.
O que sobrou do desenho antigo foi o único passo que fazia trabalho de
verdade: perguntar ao modelo. O molde agora é o `multi_image/` — síncrono,
mídia inline, resposta no mesmo turno.
"""
