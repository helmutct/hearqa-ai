"""O caminho da estação não toca AWS — nem para o banco, nem para o modelo.

A conta da AWS foi cancelada em 2026-11-01. O motor passou a rodar local: o
banco é um arquivo SQLite (`HEARQA_LOCAL_STORE`) e a classificação é o Gemini
(`AI_PROVIDER=gemini`, autenticado por application-default credentials). Nada
disso impede alguém de reintroduzir um `boto3` numa função do caminho — e o
sintoma seria uma estação que falha só na máquina de quem não tem credencial
da AWS, que é todo mundo.

⚠️ ISTO NÃO PROÍBE AWS NO REPOSITÓRIO. Auth (Cognito), S3, Polly e o
streaming do live-AI ainda a citam, e não são o foco declarado. O que se
prende aqui é o CAMINHO DA MÚSICA: `home/` e o que ele importa de `discovery/`.
"""

from __future__ import annotations

import ast
import pathlib

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "hearqa_ai"

#: Os módulos do caminho da estação. `shared/dynamodb.py` fica DE FORA de
#: propósito: ele é a fronteira que escolhe entre o SQLite local e o DynamoDB,
#: e é justamente por existir que `home/` não precisa saber de nenhum dos dois.
_DO_MOTOR = ["home"]

_AWS = {"boto3", "aioboto3", "botocore"}


def _importa_aws(arquivo: pathlib.Path) -> list[str]:
    """Os imports de AWS deste arquivo, por AST — um nome em comentário ou em
    docstring não conta, e é por isso que não se usa `grep`: `home/library.py`
    explica o comportamento numérico do boto3 em prosa, sem importá-lo."""
    arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
    achados: list[str] = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            achados += [a.name for a in no.names if a.name.split(".")[0] in _AWS]
        elif (
            isinstance(no, ast.ImportFrom)
            and no.module
            and no.module.split(".")[0] in _AWS
        ):
            achados.append(no.module)
    return achados


class TestOCaminhoDaMusicaNaoImportaAWS:
    def test_nenhum_modulo_do_motor_importa_boto3(self) -> None:
        culpados: list[str] = []
        for pasta in _DO_MOTOR:
            for arquivo in (_SRC / pasta).rglob("*.py"):
                for nome in _importa_aws(arquivo):
                    culpados.append(f"{arquivo.relative_to(_SRC)}: {nome}")
        assert not culpados, (
            "o caminho da música voltou a importar AWS:\n  "
            + "\n  ".join(culpados)
            + "\n\nO acesso ao banco passa por `shared/dynamodb`, que escolhe o "
            "SQLite local quando `HEARQA_LOCAL_STORE` está definido."
        )


class TestOProvedorDoModeloNaoEAWS:
    def test_o_default_nao_e_bedrock(self) -> None:
        """Bedrock É AWS. Um default que aponta para lá volta a medir o nada:
        a conta não existe, as chamadas falham, e os call sites falham ABERTO —
        um modelo inalcançável lê exatamente como um modelo sem resposta."""
        from hearqa_ai.config import Settings

        default = Settings.model_fields["ai_provider"].default
        assert default != "bedrock", (
            "`ai_provider` voltou a apontar para o Bedrock, que é AWS e foi "
            "cancelada — as chamadas falhariam em silêncio"
        )

    def test_o_gemini_nao_precisa_de_credencial_aws(self) -> None:
        """⚠️ O CAMINHO QUE IMPORTA. `video/vertex_client` tem DUAS vias de
        autenticação: a WIF (que troca credencial IAM da AWS por uma do
        Google) e a application-default. Sem AWS, só a segunda existe — e ela
        é escolhida quando as variáveis de WIF estão vazias, que é o default.
        """
        import inspect

        from hearqa_ai.video import vertex_client

        fonte = inspect.getsource(vertex_client.get_vertex_client)
        assert "_build_local_credentials()" in fonte, (
            "o cliente do Vertex perdeu a via de application-default "
            "credentials — sem ela, autenticar exigiria uma credencial da AWS "
            "que não existe mais"
        )
        assert "using_wif" in fonte, (
            "a escolha entre WIF e ADC sumiu; sem ela o caminho local não é "
            "alcançável"
        )
