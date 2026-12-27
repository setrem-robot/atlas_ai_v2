"""Ponte Bluetooth: o celular manda comandos direto para o Pi.

O caminho de um comando de motor e celular -> BLE -> Pi. Esta ponte anuncia um
servico BLE **padrao** — o Nordic UART Service —, recebe cada linha, confere que
e JSON e a repassa; nao interpreta nada.

O que chega aqui vai para `robo/comando/entrada`. O orquestrador e os motores
leem desse topico e nao sabem por onde o comando entrou.

**Perder a conexao para o robo.** O app manda "F" quando o dedo desce e "S"
quando sobe; se a conexao morre entre os dois, o "S" nunca chega. Esta ponte
manda uma parada de emergencia ao perder o BLE — direto no MQTT.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

from roboteye.loggingSetup import getLogger

logger = getLogger(__name__)

#: Nordic UART Service. Os mesmos do `RobotBleIds` no app — mudou aqui, muda la.
NUS_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # o celular escreve aqui
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # o robo notifica aqui

#: Teto de uma linha, o mesmo que o app usa para fatiar a rota segura
#: (`RotaSegura.paraMensagensBle`). Precisa bater com o app: uma mensagem maior
#: que isto seria recusada aqui e a rota chegaria pela metade. Nenhuma mensagem
#: de hoje chega perto — a maior, um ponto de rota, tem uns 65 bytes.
MAX_LINHA = 512

#: Quanto esperar antes de cada nova tentativa de anunciar. No arranque o radio
#: ainda esta ligando e o kernel responde `Busy (0x0a)`; visto no robo em toda
#: partida, e cinco segundos depois ja dava certo.
ESPERAS_DO_ANUNCIO_S = (1.0, 1.0, 2.0, 2.0)


def enderecoDe(origem) -> str:
    """O endereco do celular, venha ele como o bluezero quiser entregar.

    Na escrita vem o caminho do D-Bus (`/org/bluez/hci0/dev_AA_BB...`); na
    conexao, um objeto com `address`; na desconexao, o endereco em texto.
    """
    texto = str(getattr(origem, "address", origem) or "")
    return texto.rsplit("dev_", 1)[-1].replace("_", ":").upper()


def dadosDeAnuncio(uuid: str) -> str:
    """Monta o pacote de anuncio com o UUID do servico, em hexadecimal.

    O formato e o do proprio Bluetooth: um byte de tamanho, um de tipo, e os
    dados. Tipo 0x07 e "lista completa de UUIDs de 128 bits", e o UUID vai em
    ordem inversa de bytes — o padrao manda little-endian, e trocar a ordem faz
    o celular procurar por um servico que nao existe.
    """
    bytesUuid = bytes.fromhex(uuid.replace("-", ""))[::-1]
    return f"{len(bytesUuid) + 1:02x}07{bytesUuid.hex()}"


def dadosDeNome(nome: str) -> str:
    """O nome vai na resposta de varredura: no anuncio nao cabe.

    Um anuncio tem 31 bytes e o UUID de 128 bits ja consome 18. Tipo 0x09 e
    "nome completo do dispositivo".
    """
    bruto = nome.encode("utf-8")[:20]
    return f"{len(bruto) + 1:02x}09{bruto.hex()}"


def anunciarPeloKernel(nome: str = "Atlas", uuid: str = NUS_SERVICE) -> bool:
    """Poe o anuncio no ar pelo `btmgmt`, falando direto com o kernel.

    O caminho normal seria o `bluetoothd`, mas neste controlador ele recusa
    todo registro de anuncio — inclusive um vazio, e inclusive vindo do
    `bluetoothctl` — com `Invalid Parameters (0x0d)`. Pelo kernel, o mesmo
    anuncio sobe: `Instance added: 1`, e o celular passa a encontrar o robo.

    Tenta mais algumas vezes antes de devolver `False`, que derruba o servico.
    """
    for espera in ESPERAS_DO_ANUNCIO_S:
        motivo = tentarAnunciar(nome, uuid)
        if motivo is None:
            return True
        logger.info("o radio ainda nao aceitou o anuncio (%s); tento em %.0fs", motivo, espera)
        time.sleep(espera)

    motivo = tentarAnunciar(nome, uuid)
    if motivo is None:
        return True
    logger.error("nao consegui anunciar: %s", motivo)
    return False


def tentarAnunciar(nome: str, uuid: str) -> str | None:
    """Uma tentativa. Devolve o motivo da recusa, ou None se o anuncio subiu."""
    import subprocess

    def btmgmt(*args: str) -> subprocess.CompletedProcess:
        # `input=""` e nao `stdin=DEVNULL`, e a diferenca custou um servico que
        # nao subia: com a entrada apenas fechada, o `btmgmt` fica esperando
        # comandos do modo interativo e nunca retorna. Medido no robo: com
        # `DEVNULL` trava; com `input=""` volta em 0,0 s. Como servico, travar
        # aqui vira um arranque que expira em silencio depois de um minuto e meio.
        return subprocess.run(
            ["btmgmt", *args], capture_output=True, text=True, input="", timeout=15
        )

    # Nada de `advertising on` aqui, por mais tentador que pareca — e foi
    # tentador: o `advertising` aparece em `supported settings` e nao em
    # `current settings`, o que parece um radio desligado esperando ser ligado.
    #
    # Nao e. Esse comando liga o anuncio **legado**, que o kernel monta com
    # dados proprios, e ele sobrescreve a instancia registrada logo abaixo. O
    # radio passa a transmitir, o `current settings` passa a mostrar
    # `advertising`, tudo parece mais certo do que antes — e o celular deixa de
    # achar o robo, porque o UUID do servico nao esta mais no ar.
    #
    # Os dois modos se excluem. O nosso e o gerenciado, e com ele funcionando o
    # `current settings` **nao** mostra `advertising`. Confirmado no robo: com
    # o anuncio gerenciado sozinho, o app conecta com o Wi-Fi ligado, no mesmo
    # canal de 2,4 GHz e com o intervalo padrao de 1280 ms.
    btmgmt("rm-adv", "1")
    pronto = btmgmt(
        "add-adv",
        "-d",
        dadosDeAnuncio(uuid),
        "-s",
        dadosDeNome(nome),
        # `-c` marca o anuncio como conectavel; sem isso o celular ve o robo e
        # nao consegue abrir conexao.
        "-c",
        "1",
    )
    if "Instance added" in pronto.stdout:
        logger.info("anunciando %r pelo bluetooth", nome)
        return None
    return (pronto.stderr or pronto.stdout).strip()[:120]


class PonteBLE:
    """Recebe linhas JSON pelo BLE e as entrega a quem souber o que fazer.

    Nao conhece MQTT: recebe uma funcao para entregar o comando. E o mesmo
    desenho da pagina web e da escuta — quem monta as pecas e quem as liga.
    """

    def __init__(
        self,
        entregar: Callable[[dict], None],
        *,
        nome: str = "Atlas",
        adapterAddress: str | None = None,
    ) -> None:
        self.entregar = entregar
        self.nome = nome
        self.adapter = adapterAddress
        #: O que falta terminar de cada celular. Um buffer so misturava os bytes
        #: de dois conectados: meia linha de um estragava a parada do outro.
        self.buffers: dict[str, bytearray] = {}
        self.conectado = False
        self.periferico = None

    # -- montagem ----------------------------------------------------------
    def radio(self):
        """O adaptador Bluetooth a usar."""
        from bluezero import adapter

        disponiveis = list(adapter.Adapter.available())
        if not disponiveis:
            raise RuntimeError("nenhum radio bluetooth encontrado (o servico esta ligado?)")
        if self.adapter is None:
            return disponiveis[0]
        for radio in disponiveis:
            if radio.address == self.adapter:
                return radio
        raise RuntimeError(f"radio {self.adapter} nao encontrado")

    def montar(self):
        """Cria o periferico BLE, sem ainda anunciar."""
        from bluezero import peripheral

        radio = self.radio()
        endereco = radio.address

        # O nome vai no **alias do radio**, e nao no pacote de anuncio.
        #
        # Um anuncio BLE tem 31 bytes. Um UUID de 128 bits ocupa 18 deles, as
        # flags mais 3, e o nome nao cabe no que sobra — o BlueZ recusa o
        # registro inteiro com "Invalid Parameters (0x0d)", sem dizer qual
        # parametro. Pelo alias, o nome viaja na resposta de varredura, que e
        # outro pacote, e o app o le do mesmo jeito.
        try:
            radio.alias = self.nome
        except Exception as exc:
            # Amplo de proposito: o nome e conforto para quem procura no app,
            # nao requisito — o app filtra pelo UUID do servico.
            logger.debug("nao consegui nomear o radio (%s); segue sem nome", exc)

        p = peripheral.Peripheral(endereco)

        p.add_service(srv_id=1, uuid=NUS_SERVICE, primary=True)
        p.add_characteristic(
            srv_id=1,
            chr_id=1,
            uuid=NUS_RX,
            value=[],
            notifying=False,
            # `write-without-response` e o que o app usa: comando de direcao e
            # sempre substituivel, e esperar confirmacao de cada um so poria
            # atraso entre o dedo e a roda.
            flags=["write", "write-without-response"],
            write_callback=self.aoReceber,
        )
        p.add_characteristic(
            srv_id=1,
            chr_id=2,
            uuid=NUS_TX,
            value=[],
            notifying=False,
            flags=["notify"],
            notify_callback=self.aoAssinar,
        )
        p.on_connect = self.aoConectar
        p.on_disconnect = self.aoDesconectar
        self.periferico = p
        return p

    def anunciar(self) -> None:
        """Poe o servico no ar e bloqueia. Roda numa thread propria.

        Nao usa o `publish()` da biblioteca, e a razao e concreta: ele registra
        o servico GATT e **em seguida** o anuncio, e o anuncio falha neste
        controlador (`Invalid Parameters (0x0d)` vindo do proprio chip). A
        excecao acontece antes do laco de eventos comecar — e sem laco, o
        servico que ja tinha sido registrado nao responde a ninguem. O celular
        entao encontra o robo, conecta, nao acha o servico e desiste.

        Aqui as duas coisas sao separadas: o anuncio vai pelo kernel, por
        `btmgmt` (ver `anunciar_pelo_kernel`), e o que fica neste processo e
        so o GATT, com o laco rodando.
        """
        p = self.periferico or self.montar()

        for objeto in (*p.services, *p.characteristics, *p.descriptors):
            p.app.add_managed_object(objeto)
        if not p.dongle.powered:
            p.dongle.powered = True
        p.srv_mng.register_application(p.app, {})

        logger.info("servico bluetooth no ar; o celular ja pode conectar")
        try:
            p.mainloop.run()
        except KeyboardInterrupt:
            p.mainloop.quit()

    # -- eventos do radio --------------------------------------------------
    def aoConectar(self, device=None) -> None:
        self.conectado = True
        self.buffers.pop(enderecoDe(device), None)
        logger.info("celular conectado pelo bluetooth")

    def aoDesconectar(self, adapterAddress=None, deviceAddress=None) -> None:
        self.conectado = False
        self.buffers.pop(enderecoDe(deviceAddress), None)
        # O celular pode ter sumido no meio de um movimento — saiu de alcance,
        # ficou sem bateria, o app foi fechado. Esta e a ultima coisa que a
        # ponte consegue fazer por quem esta na frente do robo.
        logger.warning("celular desconectou; mandando parar")
        self.entregar({"tipo": "parada_emergencia"})

    def aoAssinar(self, notifying, characteristic) -> None:
        logger.debug("celular %s as respostas", "assinou" if notifying else "cancelou")

    # -- recepcao ----------------------------------------------------------
    def aoReceber(self, value, options=None) -> None:
        """Um pacote BLE chegou. Pode trazer meia linha, ou duas coladas."""
        celular = enderecoDe((options or {}).get("device"))
        buffer = self.buffers.setdefault(celular, bytearray())
        buffer.extend(bytes(value))

        # Primeiro tira todas as linhas completas. So depois o que sobra — o
        # trecho SEM `\n` — conta para o limite. Checar o buffer inteiro antes
        # disso descartaria uma rajada de comandos validos so porque a soma
        # deles passou de MAX_LINHA, e um "parada" no fim iria junto.
        while b"\n" in buffer:
            linha, _, resto = buffer.partition(b"\n")
            buffer[:] = resto
            self.processar(linha.strip())

        # O que restou e uma linha ainda por terminar. So ela pode crescer sem
        # limite (um emissor que nunca manda `\n`), e e so ela que se descarta.
        if len(buffer) > MAX_LINHA:
            logger.warning("linha longa demais no bluetooth; descartando")
            buffer.clear()

    def processar(self, linha: bytes | bytearray) -> None:
        if not linha:
            return
        try:
            comando = json.loads(linha)
        except (json.JSONDecodeError, UnicodeDecodeError):
            # So o tamanho: o conteudo pode ser uma senha com a linha cortada.
            logger.warning("bluetooth: linha invalida (%d bytes)", len(linha))
            return
        if not isinstance(comando, dict):
            logger.warning("bluetooth: esperava um objeto JSON, veio %s", type(comando).__name__)
            return
        self.entregar(comando)
