"""FastAPI router for /v1/library/files/* — A BIBLIOTECA NÃO ESTÁ
IMPLEMENTADA. Toda rota aqui responde 501.

⚠️ ISTO É DELIBERADO, E É UMA DÍVIDA CONHECIDA, não um bug a caçar.

Este router nunca foi implementação: era um proxy. As seis rotas repassavam
para `/api/library/files/*` do backend Java (Spring), que fazia o trabalho de
verdade — upload com URL pré-assinada do S3, detecção de duplicata, thumbnail,
extração de texto com o AWS Textract.

O Java foi apagado em 2026-12 (39.427 linhas; a AWS havia sido cancelada em
2026-11-01 e o projeto virou pessoal). A biblioteca não foi reescrita junto, por
escolha: era o maior pedaço do porte e o único com risco de regressão
silenciosa — trocar Textract por PyMuPDF é mudar de MOTOR, não portar, e a
qualidade cai em PDF escaneado, onde o Textract fazia OCR.

Por que 501 e não deixar quebrar: sem o Java, um proxy devolveria 500 com uma
falha de conexão recusada, e quem clonasse iria procurar um servidor que não
existe. 501 com mensagem diz o que falta.

**O que ainda FUNCIONA:** o RAG responde sobre o que já estava indexado
(`/v1/rag/search`). O que não entra é documento novo.

**Para reimplementar**, na ordem: arquivo em disco sob `HEARQA_LOCAL_STORE` em
vez de S3; a escada do banco local (`shared/local_store/sqlite_table.py`) para
listar/apagar/pin; PyMuPDF ou pdfplumber para o texto. Thumbnail não vale
reimplementar. Mede subindo um PDF de texto E um escaneado, e conferindo que o
texto chega ao RAG — é exatamente aqui que uma reescrita passa nos testes e
falha no uso.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.logging_config import get_logger

router = APIRouter(prefix="/v1/library", tags=["library"])
log = get_logger(__name__)

_DETALHE = (
    "The document library is not implemented. It used to proxy to the Java "
    "backend, which was removed in 2026-12 along with the cancelled AWS "
    "account; the local replacement (file on disk + PyMuPDF text extraction) "
    "has not been written yet. Documents already indexed remain searchable "
    "via /v1/rag/search."
)


def _nao_implementado() -> HTTPException:
    return HTTPException(status_code=501, detail=_DETALHE)


# Uma rota por verbo+caminho que o site chama, em vez de um catch-all: o
# cliente em `hearqa-website/src/lib/api/library.ts` espera estes caminhos, e
# um 501 em cada um é mais honesto que um 404 que sugere caminho errado.


@router.get("/files")
async def list_files(_user_sub: str = Depends(get_user_sub)) -> None:
    raise _nao_implementado()


@router.get("/files/{file_id}")
async def get_file(file_id: str, _user_sub: str = Depends(get_user_sub)) -> None:
    raise _nao_implementado()


@router.post("/files/upload")
async def prepare_upload(_user_sub: str = Depends(get_user_sub)) -> None:
    raise _nao_implementado()


@router.post("/files/{file_id}/process")
async def process_upload(file_id: str, _user_sub: str = Depends(get_user_sub)) -> None:
    raise _nao_implementado()


@router.post("/files/{file_id}/pin")
async def pin_file(file_id: str, _user_sub: str = Depends(get_user_sub)) -> None:
    raise _nao_implementado()


@router.post("/files/{file_id}/unpin")
async def unpin_file(file_id: str, _user_sub: str = Depends(get_user_sub)) -> None:
    raise _nao_implementado()


@router.delete("/files/{file_id}")
async def delete_file(file_id: str, _user_sub: str = Depends(get_user_sub)) -> None:
    raise _nao_implementado()
