#!/usr/bin/env bash
#
# Aponta o sistema para a placa de som certa e deixa os volumes utilizáveis.
#
# Existe porque duas coisas do áudio no Raspberry Pi não têm padrão bom:
#
#   - a saída padrão é o HDMI, que só toca se a tela tiver alto-falante;
#   - o NÚMERO da placa muda entre reinicializações (o dongle USB deste robô já
#     foi card 2 e virou card 0 num reboot), então gravar o número numa
#     configuração é gravar algo que vai apontar para a placa errada um dia;
#   - placas USB baratas chegam com o volume em ~30% e o ganho do microfone em
#     zero, o que faz o robô parecer mudo e surdo mesmo com tudo instalado.
#
# Uso:
#   sudo ./scripts/configurar-audio.sh              detecta e configura
#   sudo ./scripts/configurar-audio.sh --card 2     força uma placa
#   sudo ./scripts/configurar-audio.sh --hdmi       usa o HDMI mesmo assim
#   ./scripts/configurar-audio.sh --mostrar         só diz o que existe hoje
#
# É idempotente: rodar de novo apenas reescreve com os mesmos valores.

set -uo pipefail

# As duas variáveis existem para os testes; no robô ficam no padrão.
ALSA_CONF="${ROBOTEYE_ASOUND_CONF:-/etc/asound.conf}"
PROC_ASOUND="${ROBOTEYE_PROC_ASOUND:-/proc/asound}"
#: Volume de saída. 85% dá volume de sala sem entrar na parte distorcida do fim
#: do curso destas placas.
VOLUME_SAIDA=85
#: Ganho de captura. Estas placas chegam em 0 (mudas). Era 80%, e estourava:
#: medido no robô, com o zumbido da rede junto, 19% das amostras batiam no topo
#: e nenhum filtro devolve a voz cortada ali. Em 50% nenhuma bate.
GANHO_MIC=50

CARD=""
USAR_HDMI=false
SO_MOSTRAR=false

log() { echo "    $*"; }
warn() { echo "    [aviso] $*" >&2; }
fail() { echo "[erro] $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --card)    CARD="${2:?--card exige um numero}"; shift 2 ;;
        --hdmi)    USAR_HDMI=true; shift ;;
        --mostrar) SO_MOSTRAR=true; shift ;;
        -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
        *)         fail "opção desconhecida: $1 (use --help)" ;;
    esac
done

# --- o que existe -----------------------------------------------------------
mostrar() {
    echo "Placas com saída:"
    aplay -l 2>/dev/null | grep -E "^card" | sed 's/^/    /' || log "(nenhuma)"
    echo "Placas com entrada (microfone):"
    arecord -l 2>/dev/null | grep -E "^card" | sed 's/^/    /' || log "(nenhuma)"
}

if [[ "${SO_MOSTRAR}" == true ]]; then
    mostrar
    # A saída é a primeira placa do arquivo e o microfone a segunda, pelo nome
    # (hw:CARD=Device,DEV=0) ou, em arquivo antigo, pelo número (hw:2,0).
    mapfile -t EM_USO < <(sed -nE 's/^ *(slave\.)?pcm "(hw:[^"]+)".*/\2/p' "${ALSA_CONF}" 2>/dev/null)
    echo "Saída do sistema hoje: ${EM_USO[0]:-padrão do ALSA}"
    echo "Microfone do sistema hoje: ${EM_USO[1]:-${EM_USO[0]:-padrão do ALSA}}"
    exit 0
fi

[[ $EUID -eq 0 || -n "${ROBOTEYE_ASOUND_CONF:-}" ]] || fail "rode com sudo (este script escreve em ${ALSA_CONF})"

# --- qual placa -------------------------------------------------------------
# Uma placa USB plugada é uma escolha deliberada de quem montou o robô; o HDMI
# está sempre lá, queira-se ou não. Por isso a USB ganha.
if [[ -z "${CARD}" ]] && [[ "${USAR_HDMI}" == false ]]; then
    CARD="$(aplay -l 2>/dev/null | grep -iE "^card .*usb" | head -1 | sed -E 's/^card ([0-9]+).*/\1/')"
fi

if [[ -z "${CARD}" ]]; then
    CARD="$(aplay -l 2>/dev/null | grep -E "^card" | head -1 | sed -E 's/^card ([0-9]+).*/\1/')"
    [[ -z "${CARD}" ]] && fail "nenhuma placa de som encontrada (aplay -l não devolveu nada)"
    log "sem placa USB; usando a placa ${CARD}"
else
    log "usando a placa ${CARD}: $(aplay -l 2>/dev/null | grep -E "^card ${CARD}" | head -1 | sed -E 's/.*\[([^]]+)\].*/\1/')"
fi

# O microfone pode ser outra placa: caixa de som num dongle e microfone USB à
# parte, ou som pelo HDMI. Só se procura outra quando a da saída não grava.
CARD_MIC="${CARD}"
GRAVAM="$(arecord -l 2>/dev/null | grep -E "^card")"
if ! grep -qE "^card ${CARD}:" <<<"${GRAVAM}"; then
    OUTRA="$({ grep -i usb <<<"${GRAVAM}"; echo "${GRAVAM}"; } | sed -nE '1s/^card ([0-9]+).*/\1/p')"
    if [[ -n "${OUTRA}" ]]; then
        CARD_MIC="${OUTRA}"
        log "a placa ${CARD} não grava; microfone na placa ${CARD_MIC}"
    else
        warn "nenhum microfone encontrado; a Atlas vai falar, mas não ouvir"
    fi
fi

# O número da placa é do boot atual; o nome é da placa. Escrever o nome é o que
# faz esta configuração sobreviver a uma reinicialização que renumere as placas
# — coisa que já aconteceu neste robô, e que se manifesta como "o som sumiu
# sozinho" na manhã seguinte.
nome_da_placa() { sed -nE "s/^ *$1 \[([^ ]+) *\].*/\1/p" "${PROC_ASOUND}/cards" | head -1; }
alvo() {
    local nome
    nome="$(nome_da_placa "$1")"
    if [[ -n "${nome}" ]]; then echo "hw:CARD=${nome},DEV=0"; else echo "hw:$1,0"; fi
}
ALVO="$(alvo "${CARD}")"
ALVO_MIC="$(alvo "${CARD_MIC}")"

NOME_PLACA="$(nome_da_placa "${CARD}")"
if [[ -n "${NOME_PLACA}" ]]; then
    # O `ctl` (mixer) precisa da mesma proteção que o `pcm`, e por muito tempo
    # não teve: o áudio era escrito pelo nome e o mixer pelo número. Achado no
    # robô de produção com a placa USB em `card 0` e o arquivo dizendo `card 2`,
    # que hoje é uma saída HDMI — todo `amixer` do sistema mexia no volume da
    # tela em vez do da caixinha, e o robô parecia ter o volume travado.
    #
    # Entre aspas porque o ALSA precisa distinguir o nome `Device` de um número.
    CTL_CARD="\"${NOME_PLACA}\""
    log "identificada pelo nome (${NOME_PLACA}), imune a renumeração"
else
    CTL_CARD="${CARD}"
    warn "não achei o nome da placa; usando o número, que pode mudar no reboot"
fi

# dmix e dsnoop abrem a placa com um número fixo de canais, e uma placa que não
# o aceita deixa o robô mudo ou surdo. Fixo em 2/1 servia ao dongle antigo, mas
# há headsets com microfone só estéreo e viva-vozes com saída só mono. A placa
# USB diz o que aceita em /proc/asound/cardN/stream0; sem esse arquivo (HDMI),
# fica o 2/1 de sempre.
canais() {
    awk -v secao="$1:" '$0 == secao { achou = 1 } achou && /Channels:/ { print $2; exit }' \
        "${PROC_ASOUND}/card$2/stream0" 2>/dev/null
}
CANAIS_SAIDA="$(canais Playback "${CARD}")"; CANAIS_SAIDA="${CANAIS_SAIDA:-2}"
CANAIS_ENTRADA="$(canais Capture "${CARD_MIC}")"; CANAIS_ENTRADA="${CANAIS_ENTRADA:-1}"
log "canais: ${CANAIS_SAIDA} de saída, ${CANAIS_ENTRADA} de entrada"

# --- escrever o padrão do sistema -------------------------------------------
# Três camadas, e cada uma resolve um problema que já quebrou este robô:
#
#   plug     o Piper sintetiza a 22050 Hz e boa parte das placas não aceita essa
#            taxa; sem a conversão no meio, a primeira frase falha com
#            "Invalid sample rate";
#   dmix     um dongle USB é UMA placa para a caixinha e o microfone, e o ALSA a
#            entrega em modo exclusivo. Com a escuta segurando o microfone, a
#            Atlas ouvia, pensava, respondia — e não conseguia emitir som:
#            "Device unavailable". O dmix deixa a saída ser compartilhada;
#   dsnoop   o mesmo, do lado da entrada: sem ele, o `doctor` e qualquer teste
#            de microfone falham enquanto o robô está escutando.
#
# `asym` é o que junta os dois lados num único dispositivo padrão.
#
# **Quem converte a taxa importa tanto quanto o fato de converter.** Sem os
# plugins do `libasound2-plugins`, o `plug` usa interpolação linear, e ela é
# ruim de um jeito que se ouve. Medido neste robô, passando a mesma frase da voz
# Thalita (24 kHz) para os 48 kHz da placa:
#
#   conversor           brilho 6-12 kHz   lixo acima de 12 kHz   CPU
#   (fonte)                    0,3321                      —       —
#   linear                     0,2339            0,107            0,01 s
#   samplerate_medium          0,3210            0,00017          0,09 s
#   samplerate_best            0,3320            0,00038          0,26 s
#   speexrate_medium           0,3278            0,00013          0,01 s
#
# A interpolação linear joga fora 30% do brilho da voz — o sopro e o "s", o que
# separa uma voz nítida de uma abafada — e ainda devolve 10% de energia acima de
# 12 kHz que não existia no original: imagens da reamostragem, que é o que soa
# metálico. O `speexrate_medium` custa o mesmo que ela e preserva 99%.
cat > "${ALSA_CONF}" <<EOF
# Escrito por scripts/configurar-audio.sh — rode-o de novo para mudar.

# Ver o comentário no script: sem isto a conversão de taxa é feita por
# interpolação linear, e a voz perde 30% do brilho.
defaults.pcm.rate_converter "speexrate_medium"

pcm.!default {
    type asym
    playback.pcm "roboteye_saida"
    capture.pcm "roboteye_entrada"
}

pcm.roboteye_saida {
    type plug
    slave.pcm "roboteye_dmix"
}

pcm.roboteye_dmix {
    type dmix
    ipc_key 3021
    ipc_perm 0666
    slave {
        pcm "${ALVO}"
        rate 48000
        channels ${CANAIS_SAIDA}
        period_size 1024
        buffer_size 8192
    }
}

pcm.roboteye_entrada {
    type plug
    slave.pcm "roboteye_dsnoop"
}

pcm.roboteye_dsnoop {
    type dsnoop
    ipc_key 3022
    ipc_perm 0666
    slave {
        pcm "${ALVO_MIC}"
        rate 48000
        channels ${CANAIS_ENTRADA}
        period_size 1024
        buffer_size 8192
    }
}

ctl.!default {
    type hw
    card ${CTL_CARD}
}
EOF
log "${ALSA_CONF}: saída em ${ALVO}, microfone em ${ALVO_MIC}"

# --- volumes ----------------------------------------------------------------
# Nomes de controle variam entre placas; tentar vários e ignorar o que não
# existir é mais simples (e mais honesto) do que mapear cada modelo.
subir() {
    local controle="$1" valor="$2" tipo="$3" placa="$4"
    amixer -c "${placa}" sset "${controle}" "${valor}%" ${tipo} >/dev/null 2>&1 && \
        log "${controle}: ${valor}%"
}

for controle in Speaker PCM Master Headphone; do
    subir "${controle}" "${VOLUME_SAIDA}" unmute "${CARD}"
done
for controle in Mic Capture; do
    subir "${controle}" "${GANHO_MIC}" cap "${CARD_MIC}"
done

# O "Auto Gain Control" destas placas bombeia o ruído de fundo entre as frases,
# o que atrapalha justamente o reconhecimento de fala que ele deveria ajudar.
amixer -c "${CARD_MIC}" sset "Auto Gain Control" off >/dev/null 2>&1 && \
    log "Auto Gain Control: desligado"

# Guarda os níveis para o próximo arranque; sem isso, tudo volta ao padrão da
# placa no primeiro reboot e o robô parece ter emudecido sozinho.
alsactl store >/dev/null 2>&1 || log "[aviso] não consegui guardar os níveis (alsactl)"

echo
log "pronto. Teste com:  speaker-test -D default -c 2 -t sine -f 660 -l 1"
