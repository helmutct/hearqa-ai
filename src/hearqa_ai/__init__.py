"""hearqa-ai — o motor do HearQA.

Descoberta e ranking de música, intent, live-AI, IPTV, karaokê, chats, RAG,
memória e o login. Roda local: o banco é um arquivo SQLite
(`HEARQA_LOCAL_STORE`).

Era metade de um par — o backend Java (`hearqa-api`) guardava persistência,
sessão e cobrança, e este serviço só fazia as chamadas ao modelo. O Java foi
apagado em 2026-12 e este passou a ser o backend inteiro. O que ainda falta
dele está em `docs/TODO-depois-do-java.md` (fora do repositório).
"""

__version__ = "0.1.0"
