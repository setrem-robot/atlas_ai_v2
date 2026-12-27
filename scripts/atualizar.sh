#!/usr/bin/env bash
#
# Traz a versão publicada do robô e a coloca no ar — ou desiste e volta atrás.
#
# Roda de dois lugares, os dois pelo systemd (`roboteye-update.service`):
#   - no arranque da máquina, para o robô acordar já na versão publicada;
#   - quando alguém aperta "Atualizar" na página do celular.
#
# Não há timer periódico de propósito: um robô que se reinicia sozinho no meio de
# uma apresentação é pior que um robô desatualizado.
#
# Uso:
#   ./scripts/atualizar.sh                    verifica e aplica, se houver novidade
#   ./scripts/atualizar.sh --forcar           reinstala mesmo sem novidade
#   ./scripts/atualizar.sh --branch outro     de outro branch (padrão: producao)
#   ./scripts/atualizar.sh --agora            não espera a Atlas ficar ociosa

set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${REPO_DIR}/.venv"
SERVICO="roboteye"
PONTE="roboteye-ble"

BRANCH="${ROBOTEYE_UPDATE_BRANCH:-producao}"
FORCAR=false
ESPERAR_OCIOSO=true

#: Quanto esperar a Atlas terminar o que está dizendo antes de desistir da vez.
#: Uma resposta longa com voz de rede leva uns 20 s; o dobro disso é folga.
ESPERA_OCIOSO_S=45
#: Quanto dar ao robô para voltar de pé antes de considerar a atualização ruim.
ESPERA_SAUDE_S=90
#: Por quanto tempo seguido ele precisa ficar de pé para valer. Folga sobre o
#: arranque: carregar a voz vem antes de abrir a tela.
FIRME_S=21

log() { echo "[atualizar] $*"; }
fail() { echo "[atualizar] ERRO: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --forcar)  FORCAR=true; shift ;;
        --agora)   ESPERAR_OCIOSO=false; shift ;;
        --branch)  BRANCH="${2:?--branch exige um nome}"; shift 2 ;;
        -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
        *)         fail "opção desconhecida: $1 (use --help)" ;;
    esac
done

cd "${REPO_DIR}" || fail "não achei o repositório em ${REPO_DIR}"

# O systemd chama este script como root, porque reiniciar o serviço exige isso.
# Mas `git` e `pip` precisam rodar como o dono do repositório: como root, o git
# recusa a árvore ("dubious ownership") e os arquivos que ele criar ficariam
# inacessíveis para quem cuida do robô no dia a dia.
DONO="$(stat -c %U "${REPO_DIR}")"
como_dono() {
    if [[ "$(id -un)" == "${DONO}" ]]; then
        "$@"
    else
        sudo -u "${DONO}" "$@"
    fi
}

# --- 1. há novidade? --------------------------------------------------------
# No arranque, este script corre junto com a rede subindo, e perde.
#
# Medido no robô: `network-online.target` foi dado por satisfeito, o serviço
# começou, e um segundo depois o `git fetch` falhou — enquanto o próprio robô
# ainda registrava "a rede ainda nao subiu" no log da voz. O Wi-Fi associa
# antes de haver rota e DNS, e `network-online.target` não espera por isso.
#
# Duas mudanças, e nenhuma delas é "esperar mais no systemd", que atrasaria o
# arranque inteiro por uma tarefa que não é urgente:
#
#   - tenta algumas vezes, com espera crescente;
#   - desistir por falta de rede **não é falha**. Antes era `exit 1`, e o robô
#     terminava todo boot com uma unidade em vermelho no `systemctl --failed` —
#     ruído permanente que esconde a falha do dia em que houver uma de verdade.
#     Sem rede não há novidade a aplicar; o robô segue na versão que tem.
TENTATIVAS_FETCH=5
log "procurando novidade em origin/${BRANCH}"
espera=3
buscou=false
for tentativa in $(seq 1 "${TENTATIVAS_FETCH}"); do
    if como_dono git fetch --quiet origin "${BRANCH}" 2>/dev/null; then
        buscou=true
        break
    fi
    if (( tentativa < TENTATIVAS_FETCH )); then
        log "GitHub ainda fora de alcance (${tentativa}/${TENTATIVAS_FETCH}); tento em ${espera}s"
        sleep "${espera}"
        espera=$(( espera * 2 ))
    fi
done

if [[ "${buscou}" == false ]]; then
    log "sem contato com o GitHub depois de ${TENTATIVAS_FETCH} tentativas; fica para a próxima vez"
    exit 0
fi

# Fica aqui enquanto uma atualização está no meio, com o commit de antes dela. Se
# a luz cair durante o `pip`, o HEAD já é o publicado: sem este arquivo a próxima
# execução dizia "já estamos na versão publicada", com as dependências pela metade.
EM_CURSO="${REPO_DIR}/.git/atualizacao-em-curso"
# O commit que subiu e não ficou de pé. Sem lembrar dele, cada arranque tentava a
# mesma versão ruim de novo, derrubando a face por um minuto.
RECUSADA="${REPO_DIR}/.git/atualizacao-recusada"

RETOMANDO=false
if [[ -s "${EM_CURSO}" ]]; then
    RETOMANDO=true
    ATUAL="$(cat "${EM_CURSO}")"
    log "a última atualização parou no meio; refazendo a partir de ${ATUAL:0:8}"
else
    ATUAL="$(como_dono git rev-parse HEAD)"
fi
PUBLICADO="$(como_dono git rev-parse "origin/${BRANCH}")"

# Dois vazios são iguais, e foi assim que a primeira versão deste script
# anunciou "já estamos na versão publicada" sem ter conseguido ler commit nenhum
# — um robô que nunca atualiza, dizendo que está em dia.
if [[ -z "${ATUAL}" || -z "${PUBLICADO}" ]]; then
    fail "não consegui ler os commits (o git falhou; rode com --help e veja o log acima)"
fi

if [[ "${ATUAL}" == "${PUBLICADO}" && "${FORCAR}" == false && "${RETOMANDO}" == false ]]; then
    log "já estamos na versão publicada ($(como_dono git log -1 --format=%s | cut -c1-60))"
    exit 0
fi

JA_RECUSADA=false
if [[ "$(cat "${RECUSADA}" 2>/dev/null)" == "${PUBLICADO}" && "${FORCAR}" == false ]]; then
    JA_RECUSADA=true
fi
if [[ "${JA_RECUSADA}" == true && "${RETOMANDO}" == false ]]; then
    log "a versão publicada (${PUBLICADO:0:8}) já não subiu neste robô; esperando a próxima"
    log "para tentar de novo assim mesmo: ./scripts/atualizar.sh --forcar"
    exit 0
fi

log "versão publicada: $(como_dono git log -1 --format='%h %s' "origin/${BRANCH}" | cut -c1-70)"

# --- 2. a Atlas pode ser interrompida? --------------------------------------
# Quem sabe se ela está no meio de uma frase é o próprio robô, e ele responde
# isso na mesma página que serve ao celular. Perguntar a ele é mais honesto do
# que adivinhar por uso de CPU.
esta_ocupada() {
    local pin porta resposta
    pin="$(grep -sE '^ROBOTEYE_WEB_PIN=' "${REPO_DIR}/.env" | cut -d= -f2- | tr -d '[:space:]')"
    porta="$(grep -sE '^ROBOTEYE_WEB_PORT=' "${REPO_DIR}/.env" | cut -d= -f2- | tr -d '[:space:]')"
    [[ -z "${pin}" ]] && return 1        # sem PIN não dá para perguntar; segue o jogo
    resposta="$(curl -s --max-time 3 -H "X-Pin: ${pin}" \
        "http://127.0.0.1:${porta:-8080}/api/state" 2>/dev/null)" || return 1
    [[ "${resposta}" == *'"ocupado": true'* ]]
}

# Falha se ela continuar ocupada até o fim do prazo.
esperar_a_resposta() {
    [[ "${ESPERAR_OCIOSO}" == true ]] || return 0
    local esperou=0
    while esta_ocupada; do
        (( esperou >= ESPERA_OCIOSO_S )) && return 1
        log "a Atlas está no meio de uma resposta; esperando..."
        sleep 3
        esperou=$(( esperou + 3 ))
    done
}

if ! esperar_a_resposta; then
    log "ela continua ocupada depois de ${ESPERA_OCIOSO_S}s; fica para a próxima vez"
    exit 0
fi

# --- 3. aplicar -------------------------------------------------------------
# `reset --hard` porque este repositório é um espelho do publicado, não um lugar
# de trabalho: qualquer diferença local aqui é resto de depuração, e mantê-la
# faria a próxima atualização falhar num conflito que ninguém vai ver.
# `.env`, `models/` e `.venv` não são versionados, então nada disso os toca.
aplicar() {
    local alvo="$1"
    como_dono git reset --hard --quiet "${alvo}" || return 1

    # Só reinstala quando as dependências mudaram: `pip install -e` num Pi custa
    # minutos, e a maior parte das atualizações não mexe no pyproject. Compara as
    # duas versões em jogo, e não o alvo: na volta o alvo é a própria ATUAL, e ela
    # ficaria no ar com as dependências da versão que falhou.
    if [[ "${FORCAR}" == true || "${RETOMANDO}" == true ]] ||
        ! como_dono git diff --quiet "${ATUAL}" "${PUBLICADO}" -- pyproject.toml 2>/dev/null; then
        log "reinstalando as dependências (isso demora)"
        # Os extras precisam bater com o que este robô usa. Reinstalar sem o
        # `stt` num robô que escuta deixaria o microfone mudo na primeira
        # atualização que mexesse no pyproject — sem erro nenhum até alguém
        # falar com ele.
        local extras="tts,online"
        if grep -qE '^ROBOTEYE_HEARING_ENABLED=(true|1|yes|on)' "${REPO_DIR}/.env" 2>/dev/null; then
            extras="${extras},stt"
        fi
        if systemctl cat "${PONTE}" >/dev/null 2>&1; then
            extras="${extras},ble"
        fi
        como_dono "${VENV_DIR}/bin/pip" install --quiet -e "${REPO_DIR}[${extras}]" || return 1
    fi

    # De novo aqui: o `pip` leva minutos, e alguém pode ter perguntado no meio.
    # O código novo já está no disco, então desta vez o prazo vence e reinicia.
    esperar_a_resposta || log "ela não parou de falar em ${ESPERA_OCIOSO_S}s; reiniciando assim mesmo"
    systemctl restart "${SERVICO}" || return 1
    # A ponte do Bluetooth é outro processo: sem reiniciar, ela seguia com o
    # código antigo até o próximo boot. `try-` só mexe nela se já estiver rodando.
    systemctl try-restart "${PONTE}" 2>/dev/null || log "a ponte bluetooth não reiniciou"
}

# --- 4. o robô voltou de pé? ------------------------------------------------
# Não basta o systemd dizer "active", nem a página responder: ela sobe antes da
# face, e a face pode morrer logo depois no `set_mode`, com o serviço reiniciando
# em laço. O que prova é o MESMO processo de pé e atendendo por um tempo seguido.
saudavel() {
    local porta pagina=true esperou=0 firme=0 pid anterior=""
    porta="$(grep -sE '^ROBOTEYE_WEB_PORT=' "${REPO_DIR}/.env" | cut -d= -f2- | tr -d '[:space:]')"
    # Com a página desligada ela nunca responde, e toda atualização era desfeita.
    if grep -qsiE '^ROBOTEYE_WEB_ENABLED=(false|0|no|off)' "${REPO_DIR}/.env"; then
        pagina=false
    fi
    while (( esperou < ESPERA_SAUDE_S )); do
        sleep 3
        esperou=$(( esperou + 3 ))
        pid="$(systemctl show -p MainPID --value "${SERVICO}")"
        if systemctl is-active --quiet "${SERVICO}" && [[ "${pid}" == "${anterior}" ]] &&
            { [[ "${pagina}" == false ]] ||
                curl -s --max-time 3 -o /dev/null "http://127.0.0.1:${porta:-8080}/"; }; then
            firme=$(( firme + 3 ))
            (( firme >= FIRME_S )) && return 0
        else
            firme=0
        fi
        anterior="${pid}"
    done
    return 1
}

log "aplicando..."
echo "${ATUAL}" > "${EM_CURSO}"
# Já recusada e no meio: a luz caiu durante a volta. Falta só terminar de voltar.
if [[ "${JA_RECUSADA}" == false ]] && aplicar "${PUBLICADO}"; then
    if saudavel; then
        rm -f "${EM_CURSO}" "${RECUSADA}"
        log "no ar: $(como_dono git log -1 --format='%h %s' | cut -c1-70)"
        exit 0
    fi
    # Só aqui: um `pip` que falhou por falta de rede merece outra chance.
    echo "${PUBLICADO}" > "${RECUSADA}"
fi

# --- 5. deu errado: voltar para o que funcionava ----------------------------
log "a versão nova não subiu; voltando para ${ATUAL:0:8}"
if aplicar "${ATUAL}" && saudavel; then
    rm -f "${EM_CURSO}"
    log "de volta na versão anterior, e de pé"
else
    log "a versão anterior TAMBÉM não subiu — precisa de gente aqui"
    log "veja: journalctl -u ${SERVICO} -n 50"
fi
exit 1
