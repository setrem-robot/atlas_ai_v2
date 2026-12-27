"""Testes de quando o robo entende que falaram com ele."""

from __future__ import annotations

import pytest

from roboteye.hearing.gatilho import Conversa, dirigidoAoRobo


class TestFalaramComEle:
    @pytest.mark.parametrize(
        ("ouvido", "esperado"),
        [
            ("atlas quantos alunos tem o curso", "quantos alunos tem o curso"),
            ("Atlas, quantos alunos tem o curso?", "quantos alunos tem o curso"),
            # O Vosk transcreve sem acento e sem pontuacao com frequencia; o
            # nome tem de ser reconhecido nas duas formas.
            ("ATLAS me diga as horas", "as horas"),
            ("atlas por favor conte uma piada", "conte uma piada"),
        ],
    )
    def testDevolveAPerguntaSemONome(self, ouvido: str, esperado: str) -> None:
        assert dirigidoAoRobo(ouvido, "atlas") == esperado

    def testONomeNoMeioCortaOQueVeioAntes(self) -> None:
        # "...e ai a gente pergunta, Atlas, que horas sao?" — o comeco e outra
        # conversa, nao parte da pergunta.
        ouvido = "e ai a gente pergunta atlas que horas sao"
        assert dirigidoAoRobo(ouvido, "atlas") == "que horas sao"

    def testSoONomeContaComoChamado(self) -> None:
        # Sem janela, alguem que chama merece resposta em vez de silencio.
        assert dirigidoAoRobo("atlas", "atlas") == "atlas"


class TestCortesiaComONomeNoFim:
    @pytest.mark.parametrize(
        ("ouvido", "esperado"),
        [
            ("obrigado atlas", "obrigado"),
            ("Muito obrigada, Atlas!", "Muito obrigada"),
            ("tchau atlas", "tchau"),
            ("me desculpa atlas", "me desculpa"),
            ("bom dia, Atlas", "bom dia"),
            ("até amanhã atlas", "até amanhã"),
        ],
    )
    def testERespondida(self, ouvido: str, esperado: str) -> None:
        """IA-15: viravam só "me chamaram", e ela respondia "Oi?"."""
        assert dirigidoAoRobo(ouvido, "atlas", conversa=Conversa(), agora=0.0) == esperado

    @pytest.mark.parametrize(
        "ouvido",
        [
            "oi atlas",
            "ei atlas",
            "o nome do robô é atlas",
            "ele disse obrigado para o atlas",
            "bom dia pessoal esse aqui é o atlas",
            "obrigado",
            "bom dia",
        ],
    )
    def testOQueNaoECortesiaComElaNaoDispara(self, ouvido: str) -> None:
        assert dirigidoAoRobo(ouvido, "atlas", conversa=Conversa(), agora=0.0) is None


class TestCorteDaPergunta:
    @pytest.mark.parametrize(
        ("ouvido", "esperado"),
        [
            ("atlas perguntaram quem é você", "perguntaram quem é você"),
            ("atlas digamos que chova", "digamos que chova"),
            ("atlas por favor me diga as horas", "as horas"),
            ("o guarda-chuva é dela atlas que horas são", "que horas são"),
            ("atlas,que horas são", "que horas são"),
        ],
    )
    def testNaoCortaNoMeioDaPalavra(self, ouvido: str, esperado: str) -> None:
        assert dirigidoAoRobo(ouvido, "atlas") == esperado


class TestNaoEraComEle:
    def testConversaAlheiaEIgnorada(self) -> None:
        assert dirigidoAoRobo("quantos alunos tem o curso", "atlas") is None

    def testSilencioEIgnorado(self) -> None:
        assert dirigidoAoRobo("", "atlas") is None
        assert dirigidoAoRobo("   ", "atlas") is None

    def testNomeDentroDeOutraPalavraNaoConta(self) -> None:
        # "atlasse" nao e o nome dela; comparar por pedaco de texto acharia.
        assert dirigidoAoRobo("o atlasse do mapa", "atlas") is None


class TestSemPalavraDeAtivacao:
    def testTudoPassa(self) -> None:
        # Modo de teste, ou robo em sala silenciosa.
        assert dirigidoAoRobo("que horas sao", "") == "que horas sao"

    def testMasSilencioContinuaSilencio(self) -> None:
        assert dirigidoAoRobo("  ", "") is None


class TestJanelaDeConversa:
    """Chamar o nome deixa a Atlas ouvindo a frase seguinte.

    E assim que as pessoas falam — e como uma crianca fala: chama, espera o robo
    olhar, e so entao pergunta.
    """

    def testChamarEPerguntarDepoisFunciona(self) -> None:
        conversa = Conversa(janelaS=8.0)
        # "Atlas!" — so o chamado; ela fica esperando, sem responder nada.
        assert dirigidoAoRobo("atlas", "atlas", conversa=conversa, agora=0.0) is None
        # "quanto e dois mais dois?" — sem o nome, e vale.
        assert (
            dirigidoAoRobo("quanto e dois mais dois", "atlas", conversa=conversa, agora=2.0)
            == "quanto e dois mais dois"
        )

    def testAJanelaFechaSozinha(self) -> None:
        conversa = Conversa(janelaS=8.0)
        dirigidoAoRobo("atlas", "atlas", conversa=conversa, agora=0.0)
        # Passou da janela: e a sala conversando de novo, nao a pergunta.
        assert dirigidoAoRobo("que horas sao", "atlas", conversa=conversa, agora=20.0) is None

    def testResponderFechaAJanela(self) -> None:
        # Senao a conversa ao lado emendaria na frase seguinte.
        conversa = Conversa(janelaS=8.0)
        dirigidoAoRobo("atlas", "atlas", conversa=conversa, agora=0.0)
        assert dirigidoAoRobo("que horas sao", "atlas", conversa=conversa, agora=1.0)
        assert dirigidoAoRobo("e amanha", "atlas", conversa=conversa, agora=2.0) is None

    def testAPerguntaCompletaTambemAbreAJanela(self) -> None:
        # "Atlas, que horas sao?" responde e deixa a porta aberta para o
        # complemento — "e amanha?" — sem precisar chamar de novo.
        conversa = Conversa(janelaS=8.0)
        assert dirigidoAoRobo("atlas que horas sao", "atlas", conversa=conversa, agora=0.0)
        assert dirigidoAoRobo("e amanha", "atlas", conversa=conversa, agora=1.0) == "e amanha"

    def testSemSerChamadaContinuaIgnorando(self) -> None:
        conversa = Conversa(janelaS=8.0)
        assert dirigidoAoRobo("que horas sao", "atlas", conversa=conversa, agora=0.0) is None


class TestPareceRuido:
    def testPalavraSoltaEhRuido(self) -> None:
        from roboteye.hearing.gatilho import pareceRuido

        assert pareceRuido("aí")
        assert pareceRuido("um")

    def testCumprimentoEPerguntaPassam(self) -> None:
        from roboteye.hearing.gatilho import pareceRuido

        for fala in ("olá", "Obrigado", "não", "quanto é um mais cinco", "que horas são"):
            assert not pareceRuido(fala), fala

    def testPalavraComRespostaProntaPassa(self) -> None:
        from roboteye.hearing.gatilho import pareceRuido

        for fala in ("desculpa", "idiota", "piada", "kkkk", "ajuda", "horas"):
            assert not pareceRuido(fala), fala
