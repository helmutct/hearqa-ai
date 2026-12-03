"""A rota de vídeo recusa antes de gastar, e aceita o que o navegador grava.

POR QUE ESTES TESTES, E NÃO OUTROS
==================================
A rota tem uma chamada de modelo no meio, que custa dinheiro e precisa de rede.
O que se pode provar sem ela é o que decide ANTES dela — e é justamente onde
estavam os defeitos do caminho antigo:

  - `video/webm;codecs=vp9,opus` do `MediaRecorder` recusado como tipo inválido
    (o cliente tem de normalizar; o comentário em `useVideoCaptureChat.ts`
    registra que um clipe real dava 400 "Unsupported video content type")
  - o prefixo `data:` tratado como erro, quando é o que o navegador produz
  - o rótulo que não bate com os bytes, que o Vertex devolve como 400
    "malformed or corrupted" — mensagem que NÃO diz que o problema é o rótulo

A qualidade da descrição só se mede contra vídeo real, com o modelo real: é o
que o corpus faz, não um teste de unidade com um MP4 sintético.
"""

from __future__ import annotations

import base64
import os
from unittest import mock

import pytest
from pydantic import ValidationError as PydanticValidationError

from hearqa_ai.shared.errors import ValidationError
from hearqa_ai.video.agent import _check_media_type, _decode_video
from hearqa_ai.video.schemas import (
    ALLOWED_VIDEO_TYPES,
    MAX_VIDEO_BASE64_LEN,
    MAX_VIDEO_BYTES,
    VideoAnalyzeRequest,
    VideoAnalyzeResponse,
)


class TestOsBytesDoClipe:
    """`_decode_video` — citado pelo nome na docstring de `_decode_audio`."""

    def test_aceita_base64_cru(self) -> None:
        assert _decode_video(base64.b64encode(b"\x00\x01clip").decode()) == b"\x00\x01clip"

    def test_aceita_o_prefixo_data_que_o_navegador_produz(self) -> None:
        # NÃO é tolerância gratuita: `URL.createObjectURL`/`FileReader` devolvem
        # esta forma, e recusá-la transformaria o caminho mais natural do
        # cliente num erro de validação.
        cru = base64.b64encode(b"\x00\x01clip").decode()
        assert _decode_video(f"data:video/webm;base64,{cru}") == b"\x00\x01clip"

    def test_ignora_espaco_em_volta(self) -> None:
        cru = base64.b64encode(b"clip").decode()
        assert _decode_video(f"  {cru}  ") == b"clip"

    def test_base64_invalido_e_erro_do_CLIENTE(self) -> None:
        # O ponto do teste é o TIPO da exceção, não a mensagem: deixar o
        # `binascii.Error` subir daria 500, culpando o servidor por um defeito
        # de quem chamou — e um 500 vira alerta de plantão.
        with pytest.raises(ValidationError):
            _decode_video("nao@@@é@@@base64")

    def test_base64_vazio_nao_vira_chamada_de_modelo(self) -> None:
        # Base64 de zero bytes é válido como base64 e inútil como vídeo. Sem
        # esta guarda, um `Part.from_bytes(data=b"")` sai pela rede e volta
        # como erro de upstream, pago.
        with pytest.raises(ValidationError):
            _decode_video("")


class TestORotuloDoClipe:
    """`_check_media_type` — recusa aqui nomeia a causa; recusa no Vertex não."""

    @pytest.mark.parametrize("tipo", sorted(ALLOWED_VIDEO_TYPES))
    def test_aceita_cada_tipo_publicado(self, tipo: str) -> None:
        # Varre o allowlist em vez de citar três strings: um tipo acrescentado
        # ao conjunto sem o Vertex aceitá-lo passa a ser mentira publicada no
        # contrato, e este teste é onde isso aparece.
        assert _check_media_type(tipo) == tipo

    def test_normaliza_caixa_alta(self) -> None:
        assert _check_media_type("VIDEO/MP4") == "video/mp4"

    def test_recusa_o_que_o_vertex_nao_decodifica(self) -> None:
        with pytest.raises(ValidationError):
            _check_media_type("video/x-matroska")

    def test_recusa_o_tipo_COM_CODECS_que_o_MediaRecorder_da(self) -> None:
        # ⚠️ ESTA RECUSA É DELIBERADA, e é metade de um contrato: o
        # `MediaRecorder` do Chrome devolve `video/webm;codecs=vp9,opus`, e
        # quem corta no `;` é o CLIENTE, perto da gravação, onde o
        # `File` também é reetiquetado. Aceitar aqui seria consertar no
        # servidor um dado que chega errado ao S3 e ao modelo também —
        # a razão está escrita em `useVideoCaptureChat.ts`.
        with pytest.raises(ValidationError):
            _check_media_type("video/webm;codecs=vp9,opus")

    def test_nao_e_audio_nem_imagem(self) -> None:
        # A rota é de vídeo. `audio/webm` tem o mesmo contêiner e passaria por
        # um teste de prefixo preguiçoso.
        for errado in ("audio/webm", "image/png", "application/octet-stream"):
            with pytest.raises(ValidationError):
                _check_media_type(errado)


class TestOTetoDoPedido:
    """O teto vive no schema, então o 422 chega antes do corpo ser processado."""

    def test_o_pedido_minimo_e_so_o_clipe(self) -> None:
        # `media_type` e `question` têm default de propósito: o caso comum é
        # "descreva isto", e exigir os três campos faria o cliente repetir
        # constantes.
        req = VideoAnalyzeRequest(video_base64=base64.b64encode(b"clip").decode())
        assert req.media_type == "video/mp4"
        assert req.question == ""

    def test_ACEITA_O_CAMELCASE_QUE_O_CLIENTE_MANDA(self) -> None:
        # ⚠️ ESTE TESTE EXISTE PORQUE A ROTA DAVA 422 NA PRIMEIRA CHAMADA REAL.
        # O campo usava `serialization_alias`, que só vale na SAÍDA: o cliente
        # manda `{videoBase64, mediaType}` e o servidor só aceitava
        # `video_base64`. Nenhum typecheck das duas pontas vê isso, e o
        # contrato publicado também não — ele compara NOMES, e os nomes
        # batiam. Só uma requisição de verdade mostra.
        req = VideoAnalyzeRequest.model_validate(
            {"videoBase64": base64.b64encode(b"clip").decode(), "mediaType": "video/webm"}
        )
        assert req.media_type == "video/webm"
        assert _decode_video(req.video_base64) == b"clip"

    def test_aceita_tambem_o_snake_case(self) -> None:
        # As duas grafias, não uma trocada pela outra: o motor constrói o
        # pedido em snake_case nos seus próprios testes e scripts.
        req = VideoAnalyzeRequest.model_validate(
            {"video_base64": base64.b64encode(b"clip").decode(), "media_type": "video/webm"}
        )
        assert req.media_type == "video/webm"

    def test_a_resposta_sai_em_camelCase(self) -> None:
        # A outra ponta do fio: o cliente lê `latencyMs`, e um `latency_ms` no
        # JSON lê `undefined` em silêncio — o bug irmão do da voz.
        corpo = VideoAnalyzeResponse(answer="ok", latency_ms=42).model_dump(by_alias=True)
        assert corpo == {"answer": "ok", "latencyMs": 42}

    def test_clipe_vazio_nao_e_pedido_valido(self) -> None:
        # `PydanticValidationError` pelo nome, não `Exception`: um `pytest.raises
        # (Exception)` passaria também num erro de digitação do próprio teste,
        # que é um teste que não mede nada.
        with pytest.raises(PydanticValidationError):
            VideoAnalyzeRequest(video_base64="")

    def test_acima_do_teto_o_schema_recusa(self) -> None:
        with pytest.raises(PydanticValidationError):
            VideoAnalyzeRequest(video_base64="A" * (MAX_VIDEO_BASE64_LEN + 1))

    def test_o_teto_cobre_o_limite_que_o_cliente_anuncia(self) -> None:
        # ESTE TESTE JÁ PEGOU O DEFEITO QUE EXISTE PARA PEGAR. O teto era
        # `20_000_000`, digitado por parecer redondo, e ficava ABAIXO dos
        # 20.971.520 caracteres que 15 MiB de vídeo produzem — então os clipes
        # que o cliente julgou válidos eram recusados, depois de subirem
        # inteiros. Compara as duas constantes, nunca um número recalculado:
        # repetir a conta aqui provaria só que sei multiplicar.
        maior_clipe_do_cliente = base64.b64encode(b"x" * MAX_VIDEO_BYTES).decode()
        assert len(maior_clipe_do_cliente) <= MAX_VIDEO_BASE64_LEN


class TestARotaDeVerdade:
    """O FIO, não o agente.

    ⚠️ ESTA CLASSE EXISTE PORQUE UM TESTE DE UNIDADE NÃO PEGOU O DEFEITO. Os
    schemas, o agente e o contrato publicado estavam todos certos e a rota
    devolvia 422 para o corpo que o cliente manda: o alias de entrada faltava,
    e nada abaixo do HTTP vê isso. Quem achou foi um POST de verdade.

    O modelo é dublado — o que se mede aqui é validação, auth e serialização.
    A qualidade da descrição se mede ao vivo (§4.112).
    """

    @staticmethod
    def _cliente():
        from fastapi.testclient import TestClient

        from hearqa_ai.main import app

        return TestClient(app)

    @staticmethod
    def _clipe() -> str:
        return base64.b64encode(b"\x00\x01clip").decode()

    def test_o_corpo_do_CLIENTE_e_aceito(self) -> None:
        # Exatamente o que `hearqa-website/src/lib/api/video.ts` posta.
        async def dublê(_req: VideoAnalyzeRequest) -> VideoAnalyzeResponse:
            return VideoAnalyzeResponse(answer="red then blue", latency_ms=42)

        with mock.patch("hearqa_ai.video.router.analyze_video", dublê):
            r = self._cliente().post(
                "/v1/video/analyze",
                json={"videoBase64": self._clipe(), "mediaType": "video/mp4"},
            )
        assert r.status_code == 200, r.text
        # E a resposta volta em camelCase, que é como o cliente a lê.
        assert r.json() == {"answer": "red then blue", "latencyMs": 42}

    def test_analisar_um_clipe_NAO_EXIGE_CONTA(self) -> None:
        # Sem cabeçalho de autorização. `exigeConta: false` no contrato é uma
        # promessa ao cliente; isto é o que a mantém verdadeira.
        async def dublê(_req: VideoAnalyzeRequest) -> VideoAnalyzeResponse:
            return VideoAnalyzeResponse(answer="ok", latency_ms=1)

        with mock.patch("hearqa_ai.video.router.analyze_video", dublê):
            r = self._cliente().post("/v1/video/analyze", json={"videoBase64": self._clipe()})
        assert r.status_code == 200, r.text

    def test_o_tipo_com_codecs_para_no_motor_nao_no_vertex(self) -> None:
        # Recusado antes de gastar a chamada, e com um código da família 4xx —
        # "seu pedido", não "o upstream caiu".
        #
        # ⚠️ 400, NÃO 422, e a diferença é do motor, não minha: 422 é o schema
        # do FastAPI recusando a FORMA do corpo; 400 (`VAL_001`) é a validação
        # da própria aplicação recusando o CONTEÚDO. O rótulo tem forma de
        # string válida, então quem o recusa é a segunda — e a mensagem nomeia
        # os tipos aceitos, que é o que falta no 400 do Vertex.
        r = self._cliente().post(
            "/v1/video/analyze",
            json={"videoBase64": self._clipe(), "mediaType": "video/webm;codecs=vp9,opus"},
        )
        assert r.status_code == 400, r.text
        assert "video/webm" in r.text, "a recusa tem de dizer o que É aceito"

    def test_sem_clipe_e_recusado_pelo_schema(self) -> None:
        # Aqui sim 422: falta um campo obrigatório, então nem chega à rota.
        assert self._cliente().post("/v1/video/analyze", json={}).status_code == 422

    def test_UM_ROTULO_RUIM_NAO_VIRA_QUEDA_DO_SERVIDOR(self) -> None:
        # ⚠️ ACHADO PELA SUÍTE RODANDO DENTRO DO PACOTE, que não tem `.env`.
        # O cliente do Vertex era construído ANTES da validação, então sem
        # `GOOGLE_PROJECT_ID` um rótulo inválido respondia 503 "Vertex AI is
        # not configured" — o erro de quem chamou vestido de queda do servidor,
        # que manda o usuário esperar por um problema que é dele e não passa.
        #
        # Simula a máquina sem credencial EXPLICITAMENTE, em vez de depender de
        # o ambiente ter ou não `.env`: um teste que só falha em metade das
        # máquinas não prende nada.
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        with mock.patch.dict(os.environ, {"GOOGLE_PROJECT_ID": ""}, clear=False):
            try:
                r = self._cliente().post(
                    "/v1/video/analyze",
                    json={"videoBase64": self._clipe(), "mediaType": "video/x-matroska"},
                )
            finally:
                get_settings.cache_clear()

        assert r.status_code == 400, (
            f"sem credencial, um rótulo inválido devolveu {r.status_code} — "
            "a validação do pedido tem de vir antes do upstream"
        )
