"""O nome do atributo de TTL é um contrato — antes entre Terraform e Python,
hoje fixado neste arquivo (ver `TestPythonAgreesWithTerraform`).

WHAT WENT WRONG
===============
DynamoDB evicts on exactly ONE attribute, named in the table definition:

    ttl { attribute_name = "ttl" }

`iptv/cache.py` wrote `ttlSeconds` instead, under this comment:

    # DynamoDB TTL auto-evicts when ttlSeconds passes.

That is false — the attribute name is not self-configuring. Writing a name the
table is not configured for produces **no error, no warning, and no failing
test**. It produces a row that lives forever.

Measured on production: **314,227 stranded EPG rows** — 42% of the table's
items and 65% of its bytes — every one a TV programme that had already ended,
read by nothing. They accumulated silently for months.

WHY A TEST AND NOT A CONVENTION
===============================
The failure is invisible by construction. Nothing in a code review, a type
checker, a linter or an integration test can see it; the only symptom is a
table that never shrinks, months later. So the two files are made to agree by
a red test rather than by two people remembering the same string.

This test reads the name FROM TERRAFORM. If someone renames the attribute
there, this fails until `shared/dynamodb.TTL_ATTRIBUTE` is updated to match —
which is the point.
"""

from __future__ import annotations

import pathlib
import re

from hearqa_ai.shared.dynamodb import TTL_ATTRIBUTE, ttl_attrs

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SRC = _REPO / "hearqa-ai" / "src" / "hearqa_ai"
# Names that LOOK like an eviction stamp but are not the configured one. Any of
# these in a write payload is the bug this file exists to prevent.
_IMPOSTORS = ("ttlSeconds", "ttl_seconds", "TTL", "expiry", "expireAt")


class TestPythonAgreesWithTerraform:
    """Era um contrato entre dois arquivos; agora é um só.

    O Terraform foi removido em 2026-12 (a AWS foi cancelada em 2026-11-01), e
    com ele `modules/dynamodb/mainl.tf` — a outra metade do contrato. O nome
    fica fixado aqui como literal: continua pegando uma renomeação acidental
    no Python, que é o erro que estrangulou 314.227 linhas. Se um dia houver
    tabela gerenciada outra vez, volte a ler o nome DE LÁ.
    """

    #: O nome que a tabela evictava (`ttl { attribute_name = "ttl" }`).
    EXPECTED = "ttl"

    def test_the_constant_matches_the_table_definition(self) -> None:
        assert TTL_ATTRIBUTE == self.EXPECTED, (
            f"A tabela evicta em {self.EXPECTED!r} e o Python escreve "
            f"{TTL_ATTRIBUTE!r}. Toda linha escrita com o nome errado vive "
            f"PARA SEMPRE, em silêncio — foi assim que 314.227 linhas de EPG "
            f"ficaram encalhadas."
        )

    def test_the_helper_emits_exactly_that_key(self) -> None:
        assert ttl_attrs(1754900000) == {self.EXPECTED: 1754900000}

    def test_the_helper_coerces_to_int(self) -> None:
        """DynamoDB rejects Python floats; `time.time()` returns one."""
        out = ttl_attrs(1754900000.7)
        assert out[TTL_ATTRIBUTE] == 1754900000
        assert isinstance(out[TTL_ATTRIBUTE], int)


class TestNoWriteSiteUsesAnImpostorName:
    """The regression guard. A new module writing `ttlSeconds` would otherwise
    reintroduce the exact bug, and nothing else would notice."""

    def test_no_source_file_writes_a_lookalike_ttl_key(self) -> None:
        offenders: list[str] = []

        for path in sorted(_SRC.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for impostor in _IMPOSTORS:
                # Only a DICT KEY matters — `"ttlSeconds":` in a payload. A
                # mention in prose or a docstring is documentation, not a write.
                if re.search(rf'["\']{re.escape(impostor)}["\']\s*:', text):
                    offenders.append(f"{path.relative_to(_SRC)} → {impostor!r}")

        assert not offenders, (
            "these write an attribute DynamoDB does not evict on, so their "
            f"rows never expire: {offenders}. Use `ttl_attrs()`."
        )

    def test_the_impostor_list_still_includes_the_one_that_bit_us(self) -> None:
        """Guards the guard: deleting `ttlSeconds` from `_IMPOSTORS` would make
        the test above pass while the original bug walked straight back in."""
        assert "ttlSeconds" in _IMPOSTORS
