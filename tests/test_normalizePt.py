"""Testes da normalização de texto antes da síntese."""

from __future__ import annotations

import pytest

from roboteye.core.normalizePt import normalize


class TestDinheiro:
    @pytest.mark.parametrize(
        ("entrada", "esperado"),
        [
            ("R$ 25,90", "vinte e cinco reais e noventa centavos"),
            ("R$ 1,00", "um real"),
            ("R$ 1,01", "um real e um centavo"),
            ("R$ 100", "cem reais"),
            ("R$1.500,00", "mil e quinhentos reais"),
        ],
    )
    def testMoeda(self, entrada: str, esperado: str) -> None:
        assert normalize(entrada) == esperado

    def testDinheiroVemAntesDoDecimal(self) -> None:
        """Se a regra dos decimais rodasse antes, sairia "vinte e cinco vírgula noventa reais"."""
        assert "vírgula" not in normalize("R$ 25,90")


class TestHoras:
    @pytest.mark.parametrize(
        ("entrada", "esperado"),
        [
            ("15:30", "quinze e trinta"),
            ("15:00", "quinze horas"),
            ("1:00", "uma hora"),
            ("09:05", "nove e cinco"),
            ("23:59", "vinte e três e cinquenta e nove"),
        ],
    )
    def testHora(self, entrada: str, esperado: str) -> None:
        assert normalize(entrada) == esperado

    def testHoraInvalidaFicaComoEsta(self) -> None:
        """25:00 não é hora; melhor não inventar do que remontar errado."""
        assert normalize("25:00") == "25:00"


class TestOutrasFormas:
    @pytest.mark.parametrize(
        ("entrada", "esperado"),
        [
            ("35%", "trinta e cinco por cento"),
            ("100%", "cem por cento"),
            ("23°C", "vinte e três graus"),
            ("5 km", "cinco quilômetros"),
            ("1 km", "um quilômetro"),
            ("80 km/h", "oitenta quilômetros por hora"),
            ("1º", "primeiro"),
            ("a 1a aula", "a primeira aula"),
            ("10 a 20 alunos", "dez a vinte alunos"),
            ("2 a 3 horas", "dois a três horas"),
            ("às 7h", "às sete horas"),
            ("às 7h30", "às sete e trinta"),
            ("às 19:30h", "às dezenove e trinta"),
            ("30 graus Celsius", "trinta graus Celsius"),
            ("30 graus de manhã", "trinta graus de manhã"),
            ("3.5 volts", "três ponto cinco volts"),
            ("Deu 3.5.", "Deu três ponto cinco."),
            ("R$ 2 milhões", "dois milhões de reais"),
            ("R$ 2,5 milhões", "dois vírgula cinco milhões de reais"),
            ("R$ 5 mil", "cinco mil reais"),
            ("2ª", "segunda"),
        ],
    )
    def testFormas(self, entrada: str, esperado: str) -> None:
        assert normalize(entrada) == esperado

    def testAbreviacoes(self) -> None:
        assert normalize("Dr. Silva") == "doutor Silva"
        assert normalize("Sra. Costa") == "senhora Costa"


class TestPronuncia:
    @pytest.mark.parametrize("grafia", ["SETREM", "Setrem", "setrem"])
    def testSetremEOxitona(self, grafia: str) -> None:
        """Sem o acento o espeak lia "SÉ-trem"; quem é de lá diz "se-TREM"."""
        assert normalize(f"Bem-vindo à {grafia}!") == "Bem-vindo à Setrém!"

    def testSoAPalavraInteira(self) -> None:
        """Uma palavra que só contém "setrem" não é a instituição."""
        assert normalize("setremista") == "setremista"


class TestNumerosSoltos:
    @pytest.mark.parametrize(
        ("entrada", "esperado"),
        [
            ("137", "cento e trinta e sete"),
            ("3,5", "três vírgula cinco"),
            ("1.234", "mil duzentos e trinta e quatro"),
            ("-7", "menos sete"),
        ],
    )
    def testNumeros(self, entrada: str, esperado: str) -> None:
        assert normalize(entrada) == esperado


class TestFrasesInteiras:
    def testFraseComVariasFormas(self) -> None:
        texto = "Sao 15:30 e a temperatura esta em 23°C, com 40% de umidade."
        assert normalize(texto) == (
            "Sao quinze e trinta e a temperatura esta em vinte e três graus, "
            "com quarenta por cento de umidade."
        )

    def testTextoSemNumeroFicaIntacto(self) -> None:
        texto = "A prova era amanha, mas voce ja sabia disso."
        assert normalize(texto) == texto

    def testNaoMexeEmPalavraQueContemAbreviacao(self) -> None:
        """ "sra" dentro de outra palavra não é "senhora"."""
        assert normalize("compras.") == "compras."
