"""Cumprimento, agradecimento e despedida, sem passar pelo modelo.

"Oi", "obrigado" e "tchau" pedem resposta na hora, e ela e quase sempre a mesma.
As falas daqui sao as que o modelo aprendeu no treino: muda a espera, nao o jeito.
"""

from __future__ import annotations

import random
import re

from roboteye.core.humor import simplificar

_OI = r"(?:oi+|ola|opa|e ai|eai|alo|hey|ei)"
_TURNO = r"(?P<turno>bom dia|boa tarde|boa noite)"
_VAI = (
    r"(?P<vai>(?:e )?(?:tudo (?:bem|bom|certo)|como (?:e que )?(?:voce )?(?:vai|esta|ta))"
    r"(?: (?:e )?(?:com )?voce)?)"
)
_COM_ELA = r"(?: (?:atlas|robo|robozinho))?"
# Sempre a frase inteira: "oi, quantos alunos tem o curso" e pergunta, e segue adiante.
_CUMPRIMENTO = re.compile(
    rf"^(?:atlas )?(?=\w)(?:{_OI}(?: {_OI})?{_COM_ELA})?(?:(?:^| ){_TURNO}{_COM_ELA})?"
    rf"(?:(?:^| ){_VAI}{_COM_ELA})?$"
)
_OBRIGADO = re.compile(
    r"^(?:atlas )?(?:ta (?:bom|bem) |ok |certo |entendi )?"
    r"(?:muito )?(?:obrigad[ao]|valeu|agradecid[ao])"
    rf"(?: mesmo| demais)?{_COM_ELA}"
    r"(?: (?:por|pel[ao]) (?:tudo|ajuda|respostas?|informac(?:ao|oes)|atencao|conversa))?"
    rf"{_COM_ELA}$"
)
_TCHAU = re.compile(
    r"^(?:atlas )?(?:entao |falou |valeu |obrigad[ao] )?"
    r"(?:tchau(?: tchau)?|ate (?:logo|mais|amanha|breve|a proxima)"
    rf"|adeus|falou){_COM_ELA}$"
)

_OLA = ("Oi! Pode perguntar o que quiser.", "Olá! Em que posso ajudar?")
_TURNOS = {
    "bom dia": ("Bom dia! Vamos conversar?", "Bom dia! Pode perguntar."),
    "boa tarde": ("Boa tarde! O que você quer saber?", "Boa tarde! Pode perguntar."),
    "boa noite": ("Boa noite! Pode perguntar.", "Boa noite! Sigo por aqui."),
}
# Sem devolver "e com você?": a resposta seria "tudo bem", e ela cumprimentaria de novo.
_VOU_BEM = ("Tudo ótimo por aqui! Em que posso ajudar?", "Vou bem! O que você quer saber?")
_DE_NADA = ("De nada! Pode perguntar mais.", "Imagina, foi um prazer.")
_ATE = ("Tchau! Volte quando quiser conversar.", "Até logo! Volte sempre.")


def responder(fala: str) -> str | None:
    """Resposta pronta se a frase inteira for um cumprimento, obrigado ou tchau."""
    s = simplificar(fala)
    if not s or s == "atlas":
        return None
    if _OBRIGADO.match(s):
        return random.choice(_DE_NADA)
    if _TCHAU.match(s):
        return random.choice(_ATE)
    if oi := _CUMPRIMENTO.match(s):
        turno = _TURNOS.get(oi["turno"] or "")
        if oi["vai"]:
            fala = random.choice(_VOU_BEM)
            return f"{oi['turno'].capitalize()}! {fala}" if turno else fala
        return random.choice(turno or _OLA)
    return None
