"""Horas e data pelo relogio do robo: o modelo nao sabe a hora, e o Pi sabe."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from roboteye.core.humor import simplificar

_DIAS = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)
_MESES = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)

# Sempre a frase inteira: "que horas abre a biblioteca" e "em que ano estamos na
# historia" nao sao com o relogio.
_ANTES = (
    r"^(?:atlas )?(?:e )?(?:(?:me )?(?:diz|fala|ve) (?:pra mim )?|(?:voce )?sabe (?:me dizer )?)?"
)
_HORA = re.compile(
    _ANTES + r"(?:(?:que|quantas) horas? (?:sao|e|e essa|tem|que sao|eh)(?: agora| ai)?"
    r"|agora sao que horas|(?:as )?horas(?: por favor)?|qual (?:e )?a hora(?: certa| agora)?)$"
)
_SEMANA = re.compile(
    _ANTES + r"(?:(?:em )?que dia da semana (?:e hoje|estamos|e)|hoje e que dia da semana)$"
)
_DATA = re.compile(
    _ANTES + r"(?:que dia (?:e|que e) hoje|que dia (?:hoje e|estamos)|hoje e que dia"
    r"|qual (?:e )?(?:a data|o dia)(?: de)? hoje|que data (?:e )?hoje|hoje e dia quanto)$"
)
_AMANHA = re.compile(_ANTES + r"(?:que dia (?:e|vai ser) amanha|amanha e que dia)$")
_MES = re.compile(
    _ANTES + r"(?:(?:em )?que mes (?:nos )?(?:estamos|e esse|e este)|estamos em que mes)$"
)
_ANO = re.compile(
    _ANTES + r"(?:(?:em )?que ano (?:nos )?(?:estamos|e esse|e este)|estamos em que ano)$"
)


def _hora(agora: datetime) -> str:
    """Hora como "15:20", que o locutor ja le "quinze e vinte"."""
    if agora.hour in (0, 12) and agora.minute == 0:
        return "É meia-noite." if agora.hour == 0 else "É meio-dia."
    if agora.hour == 0:
        return f"É meia-noite e {agora.minute}."
    return f"{'É' if agora.hour == 1 else 'São'} {agora.hour}:{agora.minute:02d}."


def _dia(d: datetime) -> str:
    numero = "1º" if d.day == 1 else d.day
    return f"{_DIAS[d.weekday()]}, {numero} de {_MESES[d.month - 1]}"


def responder(pergunta: str, agora: datetime | None = None) -> str | None:
    """Resposta pronta se a frase inteira perguntar a hora ou a data de hoje."""
    s = simplificar(pergunta)
    d = agora or datetime.now()
    if _HORA.match(s):
        return _hora(d)
    if _SEMANA.match(s):
        return f"Hoje é {_DIAS[d.weekday()]}."
    if _DATA.match(s):
        return f"Hoje é {_dia(d)} de {d.year}."
    if _AMANHA.match(s):
        return f"Amanhã é {_dia(d + timedelta(days=1))}."
    if _MES.match(s):
        return f"Estamos em {_MESES[d.month - 1]}."
    if _ANO.match(s):
        return f"Estamos em {d.year}."
    return None
