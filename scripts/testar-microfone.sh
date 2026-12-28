#!/usr/bin/env bash
#
# Diz, em dez segundos, se o microfone está captando a sua voz.
#
# Existe porque "o robô não me ouve" tem duas causas muito diferentes — o
# microfone não capta, ou capta e o reconhecimento não entende — e olhar o log
# do robô não separa as duas. Este script separa: ele mostra a energia segundo a
# segundo enquanto você fala, e diz se o som está estourando.
#
# Abre o mesmo microfone que o robô, do mesmo jeito: a placa sai da configuração
# e a taxa é negociada com ela.
#
# Uso:
#   ./scripts/testar-microfone.sh            10 segundos
#   ./scripts/testar-microfone.sh 20         outra duração

set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SEGUNDOS="${1:-10}"

exec "${REPO_DIR}/.venv/bin/python" - "${SEGUNDOS}" "${REPO_DIR}" <<'PY'
import sys

import numpy as np
import sounddevice as sd

segundos = int(sys.argv[1])
sys.path.insert(0, f"{sys.argv[2]}/src")
from roboteye.config import ConfigError, Settings
from roboteye.hearing.ganho import ASOUND, MUITAS, TOPO
from roboteye.hearing.microfone import BLOCO, TAXA, negociarTaxa, reduzir
from roboteye.hearing.zumbido import FiltroDeRede
from roboteye.speech.devices import resolverEntrada


def desistir(*linhas):
    print()
    for linha in linhas:
        print(f"  {linha}")
    print()
    sys.exit(1)


def nao_abriu():
    # Placa ocupada some da lista do PortAudio: quem sabe se ela existe é o ALSA.
    if not any(ASOUND.glob("card[0-9]*/pcm*c")):
        desistir(
            "NENHUM MICROFONE. Ligue o adaptador USB, com o microfone na entrada ROSA,",
            "e rode de novo.",
        )
    desistir(
        "O MICROFONE NAO ABRIU. Quase sempre e o robo usando a placa. Pare o robo,",
        "teste e ligue de novo:",
        "  sudo systemctl stop roboteye",
        "  ./scripts/testar-microfone.sh",
        "  sudo systemctl start roboteye",
        "Se continuar, tire e ponha o adaptador USB, e confira o",
        "ROBOTEYE_HEARING_DEVICE no .env.",
    )


# Nenhum erro daqui vai para a tela como veio: o texto dele pode trazer o que
# está escrito no .env.
try:
    device = resolverEntrada(Settings.fromEnv().hearing.device)
except ConfigError:
    desistir("O .env tem um valor que o robo nao aceita. Corrija e rode de novo.")
try:
    nome = sd.query_devices(device, "input")["name"]
    taxa, fator = negociarTaxa(sd, device)
except Exception:
    nao_abriu()

print()
print(f"  microfone: {nome} ({taxa} Hz)")
print()
print(f"  >>> FALE SEM PARAR PELOS PROXIMOS {segundos} SEGUNDOS <<<")
print()
try:
    gravado = sd.rec(
        segundos * taxa, samplerate=taxa, channels=1, dtype="float32", device=device
    )
    sd.wait()
except Exception:
    nao_abriu()

# Como veio da placa: a conversão e o filtro escondem o corte.
no_topo = float((np.abs(gravado) >= TOPO).mean())

# O mesmo filtro que o robô usa: sem ele, o zumbido da rede domina a medida e
# tudo parece igual, com ou sem voz.
sinal = reduzir(gravado[:, 0], fator)
limpo = FiltroDeRede(TAXA).aplicar(sinal)
por_segundo = np.sqrt((limpo[: (len(limpo) // TAXA) * TAXA].reshape(-1, TAXA) ** 2).mean(axis=1))

print("  segundo  energia")
for i, valor in enumerate(por_segundo):
    print(f"  {i:5d}s   {valor:.4f}  {'#' * int(valor * 400)}")

# Quem fala sem parar enche todos os segundos por igual: a diferença aparece em
# pedaços curtos, entre as sílabas e as pausas. O primeiro décimo de segundo sai
# da conta porque o filtro parte do zero, e ali o zumbido passa por voz.
blocos = limpo[TAXA // 10 :]
blocos = blocos[: len(blocos) // BLOCO * BLOCO].reshape(-1, BLOCO)
energia = np.sqrt((blocos**2).mean(axis=1))
# Zero puro é som que a placa não entregou, e não o fundo da sala: contado, o
# chiado de um microfone mudo pareceria voz perto dele. O piso é para quando
# sobra quase nada, como um bit solto.
com_som = sinal[TAXA // 10 :][: blocos.size].reshape(-1, BLOCO).any(axis=1)
if com_som.any():
    energia = energia[com_som]
fundo, voz = np.percentile(energia, [10, 90])
variacao = voz / max(fundo, 1e-4)
print()
print(f"  fundo {fundo:.4f} | voz {voz:.4f} | variacao {variacao:.1f}x")
print(f"  no topo {no_topo:.1%} das amostras (acima de {MUITAS:.0%} estraga a voz)")
print()

# A variação é o que importa, não o nível: um microfone mudo com muito ruído dá
# nível alto e variação nenhuma, que é o caso difícil de reconhecer no olho.
# Medido com o zumbido do robô: sem voz dá até 1,5; voz a -40 dBFS, de 8 para
# cima; a -50, que já é longe demais, de 3 a 5.
if no_topo > MUITAS:
    print("  ESTOURANDO. O som chega cortado, e o robo entende errado.")
    print("    1. afaste a boca do microfone")
    print("    2. ligue o robo e fale com ele: ele baixa o ganho sozinho")
elif variacao >= 4:
    print("  MICROFONE OK — sua voz se destaca bem do fundo.")
elif variacao >= 2:
    print("  FRACO — capta, mas de longe. Aproxime o microfone ou fale mais alto.")
else:
    print("  NAO ESTA CAPTANDO. Sua voz nao muda nada no que chega. Confira:")
    print("    1. o plugue esta na entrada ROSA do adaptador (a verde e a caixinha)")
    print("    2. o plugue esta encaixado ate o fim (meio encaixado da exatamente isto)")
    print("    3. o microfone nao tem chave de mudo no cabo ou no corpo")
    print("    4. teste o microfone noutro aparelho, para descartar defeito")
PY
