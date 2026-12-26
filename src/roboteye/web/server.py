"""Pagina de configuracao servida pelo proprio robo.

O robo roda de tela cheia, sem teclado e muitas vezes preso atras de um monitor.
Trocar a voz ou apontar para outra maquina de IA exigia abrir um terminal noutro
computador, achar o IP, entrar por SSH e editar um arquivo. Aqui isso vira abrir
o navegador do celular.

**O que ela resolve de verdade.** A IA roda noutra maquina, alcancada por VPN, e
esse endereco muda: troca de rede, troca de servidor, VPN que caiu. O botao que
testa a conexao *antes* de salvar e a razao de existir desta pagina — sem ele,
descobrir que o endereco esta errado exige reiniciar o robo e esperar ele falhar
falando.

**Sobre seguranca.** A pagina mostra e altera enderecos da rede interna, faz o
robo falar e reinicia o servico. Numa rede de faculdade isso nao pode ficar
aberto, entao ha um PIN. Ele nao pretende resistir a um atacante determinado com
acesso a rede — pretende impedir que qualquer um que descubra a porta mexa no
robo. Para valer contra mais que isso, ponha o robo numa VLAN propria.

Nao ha framework aqui de proposito: uma pagina e cinco rotas cabem na biblioteca
padrao, e o robo nao precisa carregar um servidor web inteiro na memoria para
isso.
"""

from __future__ import annotations

import functools
import json
import os
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from roboteye.config import PROJECT_ROOT, Settings
from roboteye.loggingSetup import getLogger
from roboteye.web import envfile
from roboteye.web.comandos import ComandosRecebidos
from roboteye.web.conversa import ConversaWeb
from roboteye.web.estado import instantaneo
from roboteye.web.page import PAGE

logger = getLogger(__name__)

DEFAULT_PORT = 8080

#: Depois de tantas tentativas erradas de PIN, o servidor para de responder por
#: um tempo. Um PIN de seis digitos cai rapido a forca bruta sem isto.
MAX_ATTEMPTS = 5
LOCKOUT_SECONDS = 60.0

#: Chaves que a pagina pode escrever. Uma lista fechada e o que impede a pagina
#: de virar um editor arbitrario do ambiente do processo.
EDITABLE = (
    "ROBOTEYE_OLLAMA_HOST",
    "ROBOTEYE_LLM_MODEL",
    "ROBOTEYE_LLM_BACKEND",
    "ROBOTEYE_VOICE",
    "ROBOTEYE_VOICE_FALLBACK",
    "ROBOTEYE_VOICE_GAIN",
    "ROBOTEYE_VOICE_LENGTH_SCALE",
    # Os dois motores de escuta trocam resposta rapida por entender melhor, e
    # qual dos dois serve depende da sala e de quem esta falando. Editavel aqui
    # para a troca ser um toque no celular, e nao um SSH no meio de uma demo.
    "ROBOTEYE_HEARING_BACKEND",
    "ROBOTEYE_HEARING_MODEL_SIZE",
    "ROBOTEYE_HEARING_VOSK_MODEL",
    "ROBOTEYE_PERSONA",
    "ROBOTEYE_REPLY_LANGUAGE",
    "ROBOTEYE_FACE_FULLSCREEN",
    "ROBOTEYE_FACE_QUALITY",
    "ROBOTEYE_EYE_COLOR",
    "ROBOTEYE_LOG_LEVEL",
)


#: Quantos enderecos com erro lembrar. Passou disso, sai um sem bloqueio; se
#: todos estao bloqueados, o que ia ser solto primeiro.
MAX_ENDERECOS = 256
#: Teto de um pedido. A configuracao inteira tem uns 2 KB.
CORPO_MAXIMO = 64 * 1024
#: Segundos sem receber nada antes de desistir de um cliente.
ESPERA_CLIENTE_S = 10


@dataclass(frozen=True, slots=True)
class WebConfig:
    """Como a pagina de configuracao sobe."""

    host: str = "0.0.0.0"
    port: int = DEFAULT_PORT
    pin: str = ""
    envPath: Path = PROJECT_ROOT / ".env"
    #: Presente quando ha um robo vivo do outro lado para conversar. Ausente
    #: quando a pagina sobe sozinha (`roboteye web`), onde nao ha com quem falar.
    conversa: ConversaWeb | None = None
    #: Diz se a Atlas esta no meio de uma resposta. Quem pergunta e o script de
    #: atualizacao, para nao reiniciar o robo com ela falando.
    ocupado: Callable[[], bool] | None = None
    #: O que o robo esta recebendo do controle. Presente quando ha broker.
    comandos: ComandosRecebidos | None = None


class Gatekeeper:
    """Confere o PIN e segura quem erra demais."""

    def __init__(self, pin: str) -> None:
        self.pin = pin
        self.lock = threading.Lock()
        #: Erros e fim do bloqueio de cada endereco. Um contador so trancava todo
        #: mundo quando uma aba esquecida seguia consultando com o PIN antigo.
        self.erros: dict[str, tuple[int, float]] = {}

    def allows(self, offered: str | None, origem: str = "") -> bool:
        with self.lock:
            agora = time.monotonic()
            falhas, bloqueadoAte = self.erros.get(origem, (0, 0.0))
            if agora < bloqueadoAte:
                return False
            # Comparacao em tempo constante: um PIN curto comparado com `==`
            # vaza, pelo tempo de resposta, quantos digitos ja estao certos.
            #
            # `isascii()` antes: com texto fora do ASCII o `compare_digest`
            # levanta TypeError em vez de devolver False, e isso acontece fora
            # do `try` de quem chama — a requisicao morre sem resposta e o
            # cliente fica esperando. Um PIN nao-ASCII simplesmente nao confere.
            if offered and offered.isascii() and secrets.compare_digest(offered, self.pin):
                self.erros.pop(origem, None)
                return True

            falhas += 1
            if falhas >= MAX_ATTEMPTS:
                falhas, bloqueadoAte = 0, agora + LOCKOUT_SECONDS
                logger.warning(
                    "PIN errado %d vezes; pausando por %ds", MAX_ATTEMPTS, LOCKOUT_SECONDS
                )
            if origem not in self.erros and len(self.erros) >= MAX_ENDERECOS:
                del self.erros[min(self.erros, key=lambda o: self.erros[o][1])]
            self.erros[origem] = (falhas, bloqueadoAte)
            return False


class ConfigServer:
    """Servidor da pagina de configuracao, rodando numa thread propria."""

    def __init__(self, config: WebConfig) -> None:
        self.config = config
        self.gate = Gatekeeper(config.pin)
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server.server_address[1] if self.server else self.config.port

    def start(self) -> None:
        """Sobe o servidor em segundo plano. Idempotente."""
        if self.thread is not None:
            return

        handler = makeHandler(self.config, self.gate)
        self.server = ThreadingHTTPServer((self.config.host, self.config.port), handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, name="web", daemon=True)
        self.thread.start()
        logger.info("configuracao em http://%s:%d", readableHost(self.config.host), self.port)

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        self.thread = None

    def __enter__(self) -> ConfigServer:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------
def makeHandler(config: WebConfig, gate: Gatekeeper) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        serverVersion = "RobotEye"
        #: Quanto esperar por um cliente que parou de mandar. Sem isto, uma
        #: conexao aberta e calada prendia uma thread para sempre.
        timeout = ESPERA_CLIENTE_S

        def log_message(self, fmt: str, *args: Any) -> None:
            # O log padrao do http.server escreve em stderr e polui o terminal
            # do chat. Rebaixa para debug.
            logger.debug("web: " + fmt, *args)

        # -- entrada -----------------------------------------------------
        def do_GET(self) -> None:
            path = urlparse(self.path).path
            corpo = self.body()
            if corpo is None:
                return
            if path in {"/", "/index.html"}:
                self.send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/api/state":
                self.guarded(lambda _: state(config), corpo)
            elif path == "/api/robo":
                # Separado do `/api/state` de proposito: este e consultado a
                # cada poucos segundos por uma pagina aberta, enquanto aquele
                # le o `.env` e o catalogo de vozes, que nao mudam sozinhos.
                self.guarded(lambda _: robo(config), corpo)
            else:
                self.json(404, {"erro": "rota desconhecida"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            # O corpo e lido antes de qualquer decisao, inclusive antes de saber
            # se a rota existe. Responder e fechar deixando bytes por ler no
            # socket faz o sistema mandar um RST em vez do fim limpo, e o
            # cliente recebe "conexao anulada" no lugar do 404 que o servidor
            # escreveu de verdade (WinError 10053 no Windows; no Linux depende
            # do tamanho do corpo e passa batido quase sempre).
            corpo = self.body()
            if corpo is None:
                return
            rotas = {
                "/api/config": lambda body: save(config, body),
                "/api/test/llm": testLlm,
                "/api/test/voice": testVoice,
                "/api/restart": restart,
                "/api/conversar": lambda body: conversar(config, body),
                "/api/atualizar": atualizar,
            }
            handler = rotas.get(path)
            if handler is None:
                self.json(404, {"erro": "rota desconhecida"})
                return
            self.guarded(handler, corpo)

        # -- apoio -------------------------------------------------------
        def guarded(self, action, corpo: dict[str, Any]) -> None:
            if not gate.allows(self.headers.get("X-Pin"), self.client_address[0]):
                self.json(401, {"erro": "PIN invalido ou tentativas demais"})
                return
            try:
                self.json(200, action(corpo))
            except Exception as exc:
                logger.exception("falha na pagina de configuracao")
                self.json(500, {"erro": str(exc)})

        def body(self) -> dict[str, Any] | None:
            """O JSON recebido, ou None se o tamanho foi recusado (ja respondido).

            E lido antes do PIN (ver `do_POST`), entao o teto e o que impede
            alguem sem PIN de encher a memoria do robo.
            """
            tamanho = self.headers.get("Content-Length") or "0"
            # O `len` antes: o `int` levanta ValueError acima de 4300 digitos.
            if not tamanho.isdecimal() or len(tamanho) > 9 or int(tamanho) > CORPO_MAXIMO:
                self.close_connection = True
                self.json(413, {"erro": "pedido grande demais ou sem tamanho valido"})
                return None
            length = int(tamanho)
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw)
            except ValueError:  # JSON torto, ou texto que nao e UTF-8
                return {}
            return data if isinstance(data, dict) else {}

        def json(self, status: int, payload: dict[str, Any]) -> None:
            self.send(status, json.dumps(payload).encode("utf-8"), "application/json")

        def send(self, status: int, body: bytes, contentType: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", contentType)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    return Handler


def state(config: WebConfig) -> dict[str, Any]:
    """Configuracao atual mais o que o catalogo oferece."""
    from roboteye import voiceCatalog

    valores = envfile.read(config.envPath)
    vozes = [
        {
            "key": key,
            "descricao": spec.description,
            "idioma": spec.language,
            "online": spec.engine == "edge",
        }
        for key, spec in sorted(voiceCatalog.CATALOG.items())
    ]
    personas = sorted(
        p.stem for p in (PROJECT_ROOT / "persona").glob("*.md") if not p.stem.endswith(".memoria")
    )
    return {
        "config": {chave: valores.get(chave, "") for chave in EDITABLE},
        "vozes": vozes,
        "personas": personas,
        "conversa": {
            "disponivel": config.conversa is not None,
            "falas": config.conversa.falas() if config.conversa else [],
        },
        "ocupado": bool(config.ocupado and config.ocupado()),
        "atualizacao": {"disponivel": atualizacaoInstalada()},
    }


def robo(config: WebConfig) -> dict[str, Any]:
    """Como o robo esta, mais o que ele esta obedecendo."""
    estado = instantaneo(PROJECT_ROOT)
    estado["controle"] = (
        config.comandos.instantaneo()
        if config.comandos is not None
        else {"atual": None, "recebendo": False, "ultimos": [], "total": 0}
    )
    return estado


#: Unidade systemd que traz a versao publicada. Ver `scripts/atualizar.sh`.
UPDATE_UNIT = "roboteye-update.service"


@functools.cache  # nao muda com o robo rodando, e a pagina pergunta a cada 3 s
def atualizacaoInstalada() -> bool:
    """Se ha um robo instalado como servico, com o atualizador junto.

    Rodando da arvore de desenvolvimento nao ha unidade nenhuma, e o botao nao
    deve aparecer prometendo o que nao pode cumprir.
    """
    try:
        return (
            subprocess.run(
                ["systemctl", "cat", UPDATE_UNIT],
                capture_output=True,
                timeout=5,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def atualizar(_: dict[str, Any]) -> dict[str, Any]:
    """Dispara a busca pela versao publicada e volta na hora.

    Nao espera o resultado de proposito: a atualizacao reinicia justamente o
    processo que esta respondendo esta requisicao, entao esperar seria esperar a
    propria morte. O `--no-block` entrega ao systemd e devolve; quem quiser
    acompanhar le `journalctl -u roboteye-update`.
    """
    if not atualizacaoInstalada():
        return {"erro": f"{UPDATE_UNIT} nao esta instalado (rode o setup com --service)"}

    try:
        # `sudo -n`: a regra instalada pelo setup permite exatamente este
        # comando, sem senha. Falhar aqui quer dizer que a regra nao esta la.
        pronto = subprocess.run(
            ["sudo", "-n", "systemctl", "start", "--no-block", UPDATE_UNIT],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"erro": f"nao consegui disparar a atualizacao: {exc}"}

    if pronto.returncode != 0:
        detalhe = (pronto.stderr or pronto.stdout).strip()[:200]
        return {"erro": f"nao consegui disparar a atualizacao: {detalhe}"}
    return {"disparado": True}


def conversar(config: WebConfig, body: dict[str, Any]) -> dict[str, Any]:
    """Entrega ao robo o que foi digitado no celular.

    A resposta desta chamada e so o aceite. O que a Atlas responde sai pela voz
    e pela face — e um robo, nao um chat — e aparece na pagina na proxima
    leitura do estado, que e como ela ja se atualiza.
    """
    if config.conversa is None:
        return {"erro": "nao ha robo rodando para conversar (a pagina subiu sozinha)"}

    texto = str(body.get("texto") or "").strip()
    if not texto:
        return {"erro": "texto vazio"}
    config.conversa.enviar(texto)
    return {"enviado": texto}


def save(config: WebConfig, body: dict[str, Any]) -> dict[str, Any]:
    """Grava as chaves permitidas e confere que o resultado ainda carrega."""
    changes = {chave: str(body[chave]).strip() for chave in EDITABLE if chave in body}
    if not changes:
        return {"salvo": 0}

    # Um salvamento por vez, do ler ao conferir: dois ao mesmo tempo desfaziam um
    # a mudanca do outro.
    with _SALVAR_LOCK:
        anterior = envfile.read(config.envPath)
        envfile.update(config.envPath, changes)

        # Uma configuracao invalida so apareceria no proximo arranque, quando o
        # robo ja nao teria como avisar. Melhor conferir agora e desfazer.
        try:
            validate(config.envPath)
        except Exception as exc:
            envfile.update(config.envPath, {c: anterior.get(c, "") for c in changes})
            raise ValueError(f"configuracao recusada, nada foi mudado: {exc}") from exc

    return {"salvo": len(changes), "reiniciar": True}


#: `os.environ` e do processo inteiro, e a validacao precisa mexer nele.
#: Duas validacoes ao mesmo tempo se atrapalhariam.
_ENV_LOCK = threading.Lock()
_SALVAR_LOCK = threading.Lock()


def validate(envPath: Path) -> Settings:
    """Confere se o arquivo, como esta agora, produz uma configuracao valida.

    Nao da para simplesmente chamar `Settings.from_env(env_file=...)`: ela usa
    `load_dotenv(override=False)`, que respeita o que ja esta no ambiente. Como
    o robo carregou o `.env` ao subir, os valores antigos continuam em
    `os.environ` e o arquivo recem-escrito seria ignorado — a conferencia
    aprovaria qualquer coisa, inclusive uma voz que nao existe.

    Entao o ambiente e trocado pelo conteudo do arquivo, a configuracao e
    montada, e o ambiente volta ao que era. O robo em execucao nao percebe:
    ele so le a configuracao ao arrancar.
    """
    valores = envfile.read(envPath)
    anterior = dict(os.environ)

    with _ENV_LOCK:
        try:
            for chave in [c for c in os.environ if c.startswith("ROBOTEYE_")]:
                del os.environ[chave]
            os.environ.update({c: v for c, v in valores.items() if c.startswith("ROBOTEYE_")})
            # Um caminho inexistente impede `from_env` de recarregar o arquivo
            # por cima do ambiente que acabamos de montar.
            return Settings.fromEnv(envFile=envPath.parent / ".env.nao-existe")
        finally:
            os.environ.clear()
            os.environ.update(anterior)


def testLlm(body: dict[str, Any]) -> dict[str, Any]:
    """Bate na maquina da IA e diz o que achou — sem precisar salvar antes.

    E o coracao da pagina. O endereco vem por VPN e muda de lugar; poder testar
    um candidato antes de grava-lo evita o ciclo de salvar, reiniciar e esperar
    o robo falhar falando para so entao descobrir que o IP estava errado.
    """
    from roboteye.llm.probe import probeOllama

    resultado = probeOllama(str(body.get("host") or ""))
    if not resultado.ok:
        return {"ok": False, "erro": resultado.error, "host": resultado.host}
    return {
        "ok": True,
        "host": resultado.host,
        "ms": resultado.latencyMs,
        "modelos": list(resultado.models),
    }


def testVoice(body: dict[str, Any]) -> dict[str, Any]:
    """Faz o robo falar uma frase, para conferir voz e alto-falante de uma vez."""
    from roboteye.speech.factory import createTtsEngine
    from roboteye.speech.player import createAudioSink
    from roboteye.speech.speaker import synthesizePolished

    texto = str(body.get("texto") or "Oi! Estou funcionando.").strip()[:200]
    settings = Settings.fromEnv()

    engine = createTtsEngine(settings.voice)
    sink = createAudioSink(settings.voice)
    try:
        blocos = 0
        for chunk in synthesizePolished(engine, texto, language=settings.voice.language):
            sink.start(chunk.format)
            sink.write(chunk.audio)
            blocos += 1
    finally:
        sink.close()
        engine.close()

    return {"ok": blocos > 0, "voz": settings.voice.voice, "motor": settings.voice.engine}


def restart(_: dict[str, Any]) -> dict[str, Any]:
    """Reinicia o servico para a configuracao nova valer.

    Tenta sem `sudo` primeiro (vale quando a pagina roda como root ou ha sessao
    ativa) e depois com `sudo -n`, que e o caminho no robo instalado: o servico
    roda como o usuario do robo e, sem sessao grafica, o polkit recusa o
    `systemctl restart` — em silencio, com codigo de saida 1 e nada no stderr.
    A regra que libera exatamente este comando e instalada por
    `scripts/setup-raspberry-pi.sh --service`.
    """
    import shutil
    import subprocess

    if shutil.which("systemctl") is None:
        return {"ok": False, "erro": "sem systemd aqui; reinicie o robo a mao"}

    tentativas = (
        ["systemctl", "restart", "roboteye.service"],
        ["sudo", "-n", "systemctl", "restart", "roboteye.service"],
    )
    ultimo = ""
    for comando in tentativas:
        try:
            resultado = subprocess.run(comando, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            ultimo = str(exc)
            continue
        if resultado.returncode == 0:
            return {"ok": True}
        ultimo = (resultado.stderr or resultado.stdout).strip() or "systemctl recusou"

    return {
        "ok": False,
        "erro": f"{ultimo} — rode o setup com --service para liberar o reinicio pela pagina",
    }


def readableHost(host: str) -> str:
    return "<ip-do-robo>" if host in {"0.0.0.0", ""} else host


def generatePin() -> str:
    """PIN de seis digitos, sorteado de forma criptografica."""
    return f"{secrets.randbelow(1_000_000):06d}"
