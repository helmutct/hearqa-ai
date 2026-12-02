"""O perfil e o perfil de voz — `/v1/users/*`.

Vieram do backend Java em 2026-12. O que estes testes prendem é o CONTRATO que
o site já consome (`hearqa-website/src/lib/api/users.ts`): uma mudança de nome
de campo aqui quebra a tela de ajustes e o copiloto de entrevista, em silêncio.
"""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.auth_bff.hash import gerar
from hearqa_ai.main import app

_EMAIL = "dono@example.com"
_SENHA = "senha-de-teste-longa"


@pytest.fixture(autouse=True)
def _conta(monkeypatch, tmp_path):
    from hearqa_ai.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "auth_email", _EMAIL, raising=False)
    monkeypatch.setattr(s, "auth_password_hash", gerar(_SENHA), raising=False)
    monkeypatch.setattr(s, "auth_signing_key", "chave-de-teste", raising=False)
    # Banco local por teste: sem isto um teste veria o perfil escrito pelo
    # anterior e "passar" significaria apenas "rodou depois do outro".
    monkeypatch.setenv("HEARQA_LOCAL_STORE", str(tmp_path / "t.db"))
    return s


@pytest.fixture
def cli():
    with TestClient(app, base_url="https://testserver") as c:
        r = c.post("/v1/auth/login", json={"email": _EMAIL, "password": _SENHA})
        assert r.status_code == 200, r.text
        c.headers["Authorization"] = f"Bearer {r.json()['id_token']}"
        yield c


class TestOPerfil:
    def test_um_usuario_novo_tem_perfil_vazio_nao_erro(self, cli):
        """Perfil ausente é usuário novo, não falha. Um 404 aqui faria a tela
        de ajustes mostrar erro na primeira abertura."""
        r = cli.get("/v1/users/profile")
        assert r.status_code == 200
        body = r.json()
        assert body["email"] == _EMAIL
        assert body["name"] is None

    def test_o_email_vem_do_token_nao_do_banco(self, cli):
        """Guardar o e-mail numa segunda cópia só cria uma para ficar velha."""
        assert cli.get("/v1/users/profile").json()["email"] == _EMAIL

    def test_grava_e_le_de_volta(self, cli):
        cli.put("/v1/users/profile", json={"name": "Quem Instalou"})
        assert cli.get("/v1/users/profile").json()["name"] == "Quem Instalou"

    def test_gravar_UM_campo_nao_apaga_os_outros(self, cli):
        """⚠️ A TELA DE AJUSTES MANDA UM CAMPO POR VEZ. Um `put` que
        substituísse a linha transformaria "mudei meu nome" em "apaguei meu
        idioma" — e o usuário só descobriria depois."""
        cli.put("/v1/users/profile", json={"name": "Nome", "preferredLanguage": "pt"})
        cli.put("/v1/users/profile", json={"name": "Outro Nome"})

        body = cli.get("/v1/users/profile").json()
        assert body["name"] == "Outro Nome"
        assert body["preferredLanguage"] == "pt", "o idioma foi apagado ao salvar o nome"

    def test_null_explicito_apaga_o_campo(self, cli):
        """Diferente de "não mandou": mandar `null` é pedir para limpar."""
        cli.put("/v1/users/profile", json={"preferredLanguage": "pt"})
        cli.put("/v1/users/profile", json={"preferredLanguage": None})
        assert cli.get("/v1/users/profile").json()["preferredLanguage"] is None

    def test_createdAt_e_escrito_uma_vez_e_nao_muda(self, cli):
        cli.put("/v1/users/profile", json={"name": "A"})
        primeiro = cli.get("/v1/users/profile").json()["createdAt"]
        cli.put("/v1/users/profile", json={"name": "B"})
        assert cli.get("/v1/users/profile").json()["createdAt"] == primeiro

    def test_sem_token_e_401(self):
        with TestClient(app, base_url="https://testserver") as anon:
            assert anon.get("/v1/users/profile").status_code == 401


class TestOPerfilDeVoz:
    """O copiloto de entrevista lê isto a cada sessão para separar a voz do
    usuário da do interlocutor."""

    def test_sem_calibracao_e_404_nao_200_vazio(self, cli):
        """⚠️ O CLIENTE DEPENDE DO 404. `fetchVoiceProfile` o traduz para
        `null` = "ainda não calibrou". Um 200 com corpo vazio iria para o cache
        local como se FOSSE um perfil, e o filtro de voz ficaria desligado sem
        ninguém notar."""
        assert cli.get("/v1/users/voice-profile").status_code == 404

    def test_grava_e_le_com_o_nome_de_campo_do_cliente(self, cli):
        """`embeddingB64`, não `embedding`: é o nome que o site lê."""
        emb = base64.b64encode(b"x" * 64).decode()
        r = cli.put("/v1/users/voice-profile", json={"embeddingB64": emb})
        assert r.status_code == 200
        assert r.json()["success"] is True
        assert r.json()["updatedAt"], "o cliente usa o updatedAt para invalidar o cache"

        lido = cli.get("/v1/users/voice-profile")
        assert lido.status_code == 200
        assert lido.json()["embeddingB64"] == emb

    def test_apagar_volta_a_404(self, cli):
        emb = base64.b64encode(b"y" * 64).decode()
        cli.put("/v1/users/voice-profile", json={"embeddingB64": emb})
        assert cli.delete("/v1/users/voice-profile").status_code == 200
        assert cli.get("/v1/users/voice-profile").status_code == 404

    def test_um_embedding_gigante_e_recusado(self, cli):
        """Barra um upload de arquivo disfarçado de embedding."""
        r = cli.put("/v1/users/voice-profile", json={"embeddingB64": "A" * 9000})
        assert r.status_code == 422

    def test_apagar_o_perfil_apaga_a_voz(self, cli):
        """Senão o embedding de voz de alguém sobrevive à exclusão da conta."""
        emb = base64.b64encode(b"z" * 64).decode()
        cli.put("/v1/users/voice-profile", json={"embeddingB64": emb})
        cli.delete("/v1/users/profile")
        assert cli.get("/v1/users/voice-profile").status_code == 404


class TestOExportDeDados:
    def test_devolve_o_perfil_e_nao_o_embedding(self, cli):
        """O embedding são 256 floats em base64: não diz nada a um humano, e o
        export existe para ser lido."""
        emb = base64.b64encode(b"w" * 64).decode()
        cli.put("/v1/users/profile", json={"name": "Dono"})
        cli.put("/v1/users/voice-profile", json={"embeddingB64": emb})

        body = cli.get("/v1/users/data-export").json()
        assert body["profile"]["name"] == "Dono"
        assert body["voiceProfile"]["calibrated"] is True
        assert emb not in str(body)


class TestOAccessStatus:
    """O cliente gate a UI nisto (`usePermissions.ts`, `UserAuthGuard.tsx`).
    Era um gate por plano; hoje é a conta única."""

    def test_a_conta_configurada_pode_tudo(self, cli):
        r = cli.get("/v1/users/access-status")
        assert r.status_code == 200
        body = r.json()
        assert body["accessAllowed"] is True
        # Os quatro nomes que o cliente conhece (`Permission` em
        # usePermissions.ts). Faltar um ESCONDE uma aba do portal.
        #
        # ⚠️ `"live_tv"` é o nome novo da permissão que se chamava `"iptv"`: o
        # IPTV saiu em 2026-12, a permissão não — ela guarda `/v1/home/live` e
        # `/v1/home/news`, canais 24/7 GRATUITOS do YouTube. O nome antigo
        # viajou ao lado do novo até o portal parar de pedir por ele.
        assert set(body["permissions"]) == {
            "live_tv", "music", "video", "advanced",
        }

    def test_sem_token_e_401(self):
        with TestClient(app, base_url="https://testserver") as anon:
            assert anon.get("/v1/users/access-status").status_code == 401


class TestOBancoLocalVemDoEnvTambem:
    """⚠️ MEDIDO AO VIVO. `HEARQA_LOCAL_STORE` escrito no `.env` — exatamente
    onde o `.env.example` manda — não tinha efeito: o `pydantic-settings`
    carrega o `.env` para o objeto de settings, não para `os.environ`, e
    `local_store_path()` só lia o ambiente. O store caía no DynamoDB (que não
    existe) e QUALQUER rota com persistência devolvia 500 com
    `UnrecognizedClientException` — a dois passos da causa.
    """

    def test_o_campo_existe_no_settings(self):
        """Sem a declaração, `extra="ignore"` descarta a chave do `.env` em
        silêncio e não há o que ler."""
        from hearqa_ai.config import Settings

        assert "hearqa_local_store" in Settings.model_fields

    def test_o_caminho_sai_do_settings_quando_o_ambiente_esta_vazio(self, monkeypatch, tmp_path):
        from hearqa_ai.config import get_settings
        from hearqa_ai.shared.local_store.sqlite_table import local_store_path

        monkeypatch.delenv("HEARQA_LOCAL_STORE", raising=False)
        alvo = tmp_path / "doenv.db"
        monkeypatch.setattr(get_settings(), "hearqa_local_store", str(alvo), raising=False)

        assert local_store_path() == alvo

    def test_o_ambiente_vence_o_env(self, monkeypatch, tmp_path):
        """Um `HEARQA_LOCAL_STORE=` na linha de comando tem de sobrepor o
        `.env` — é o que permite um banco por experimento."""
        from hearqa_ai.config import get_settings
        from hearqa_ai.shared.local_store.sqlite_table import local_store_path

        do_env = tmp_path / "do-env.db"
        do_ambiente = tmp_path / "do-ambiente.db"
        monkeypatch.setattr(get_settings(), "hearqa_local_store", str(do_env), raising=False)
        monkeypatch.setenv("HEARQA_LOCAL_STORE", str(do_ambiente))

        assert local_store_path() == do_ambiente
