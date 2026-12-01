"""Filtros de texto usados nas telas (Jinja)."""


def formatar_fone(value) -> str:
    """19998765432 -> (19) 99876-5432; deixa como está o que não reconhecer."""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) == 11:
        return f"({digits[:2]}) {digits[2:7]}-{digits[7:]}"
    if len(digits) == 10:
        return f"({digits[:2]}) {digits[2:6]}-{digits[6:]}"
    return str(value or "")


def registrar(templates) -> None:
    templates.env.filters["fone"] = formatar_fone
