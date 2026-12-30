"""
Mesmo artigo em coleções diferentes, com o início do corpo diferente: um dos
XML tem a página de rosto (título, autores, resumos) no corpo e o outro não.

Ex.: Psicologia USP, S0103-65642009000300003 (scl) e
S1678-51772009000300003 (psi)
"""

from unittest.mock import patch

from pid_provider.models import PidProviderXML
from pid_provider.tests.test_register_multi_collection import (
    PSI_V2,
    SCL_V2,
    TITLE,
    XML_TEMPLATE,
    RegisterSameArticleInDifferentCollectionsTestBase,
    make_xml_with_pre,
)

FRONT_PAGE = (
    f"<p>{TITLE}</p><p>Maria Silva; João Souza</p>"
    "<p>Universidade de São Paulo, Instituto de Psicologia, São Paulo, Brasil</p>"
    "<p>RESUMO</p><p>O trabalho examina de que modo o vínculo com o semelhante "
    "participa da formação psíquica, com base na leitura de textos clássicos e "
    "na análise de casos atendidos em uma clínica escola ao longo de dez "
    "anos.</p><p>Palavras-chave: sujeito; laço social; psicanálise</p>"
)
AUTHORS_START = "<contrib-group>"
AUTHORS_END = "</contrib-group>"


def remove_authors(content):
    start = content.index(AUTHORS_START)
    end = content.index(AUTHORS_END) + len(AUTHORS_END)
    return content[:start] + content[end:]


def get_content(pid_v2, journal_acron, front_page=False, authors=True):
    content = XML_TEMPLATE.format(pid_v2=pid_v2, journal_acron=journal_acron)
    if front_page:
        content = content.replace("<body>", f"<body>{FRONT_PAGE}")
    if not authors:
        content = remove_authors(content)
    return content


def scl_xml(front_page=True, authors=True, v3=None):
    content = get_content(SCL_V2, "pusp", front_page, authors)
    xml_with_pre = make_xml_with_pre(SCL_V2, "pusp", "scl", content)
    if v3:
        xml_with_pre.v3 = v3
    return xml_with_pre


def psi_xml(front_page=False, authors=True, v3=None, content=None):
    content = content or get_content(PSI_V2, "psicousp", front_page, authors)
    xml_with_pre = make_xml_with_pre(PSI_V2, "psicousp", "psi", content)
    if v3:
        xml_with_pre.v3 = v3
    return xml_with_pre


def remove_body(content):
    start = content.index("<body>")
    end = content.index("</body>") + len("</body>")
    return content[:start] + content[end:]


class IdentifyArticleWithDifferentBodyBeginningTest(
    RegisterSameArticleInDifferentCollectionsTestBase
):
    def assert_same_article(self, first_xml, second_xml):
        first = self.register(first_xml, "first")
        second = self.register(second_xml, "second")
        self.assertEqual(second["event_status"], "updated")
        self.assert_same_article_registered_once(first, second)

    def test_registered_xml_has_the_front_page(self):
        self.assert_same_article(scl_xml(front_page=True), psi_xml(front_page=False))

    def test_input_xml_has_the_front_page(self):
        self.assert_same_article(psi_xml(front_page=False), scl_xml(front_page=True))

    def test_article_without_authors(self):
        self.assert_same_article(
            scl_xml(front_page=True, authors=False),
            psi_xml(front_page=False, authors=False),
        )

    def test_other_article_without_authors_and_with_the_same_title(self):
        # ex.: dois editoriais na mesma página, com textos diferentes
        content = get_content(PSI_V2, "psicousp", authors=False)
        start, end = content.index("<body>"), content.index("</body>")
        content = (
            content[:start]
            + "<body><p>Este número reúne trabalhos sobre a clínica em hospitais "
            "gerais e o papel da equipe multiprofissional no cuidado com os "
            "pacientes, além de duas resenhas e de uma entrevista com a primeira "
            "diretora do serviço, que relata a história da instituição.</p>"
            + content[end:]
        )
        first = self.register(scl_xml(front_page=True, authors=False), "first")
        second = self.register(psi_xml(content=content), "second")

        self.assertEqual(second["event_status"], "created")
        self.assertNotEqual(first["v3"], second["v3"])

    def test_registered_xml_is_not_read_if_other_data_are_different(self):
        self.register(scl_xml(front_page=True), "first")
        content = (
            get_content(PSI_V2, "psicousp")
            .replace(TITLE, "Clínica e instituição hospitalar")
            .replace("Silva", "Pereira")
            .replace("Souza", "Almeida")
        )
        with patch.object(PidProviderXML, "get_body_text") as mock_get_body_text:
            second = self.register(psi_xml(content=content), "second")

        self.assertEqual(second["event_status"], "created")
        mock_get_body_text.assert_not_called()

    def test_registered_xml_is_not_read_if_the_article_is_already_approved(self):
        self.register(scl_xml(front_page=False), "first")
        with patch.object(PidProviderXML, "get_body_text") as mock_get_body_text:
            second = self.register(psi_xml(front_page=False), "second")

        self.assertEqual(second["event_status"], "updated")
        mock_get_body_text.assert_not_called()

    def test_unreadable_registered_xml_does_not_change_the_record(self):
        self.register(scl_xml(front_page=True), "first")
        registered = PidProviderXML.objects.get()
        registered.current_version.file.delete()

        self.assertEqual(registered.get_body_text(), "")
        updated = registered.updated
        registered.refresh_from_db()
        self.assertEqual(registered.updated, updated)


class IdentifyArticleWithoutBodyTest(RegisterSameArticleInDifferentCollectionsTestBase):
    """
    Um dos XML não tem corpo (ex.: o texto está somente em PDF na coleção): o
    resultado não depende da ordem em que são registrados
    """

    def get_psi_xml_without_body(self, authors=True, title=TITLE):
        content = get_content(PSI_V2, "psicousp", authors=authors)
        return psi_xml(content=remove_body(content).replace(TITLE, title))

    def test_input_xml_has_no_body(self):
        first = self.register(scl_xml(), "first")
        second = self.register(self.get_psi_xml_without_body(), "second")
        self.assert_same_article_registered_once(first, second)

    def test_registered_xml_has_no_body(self):
        first = self.register(self.get_psi_xml_without_body(), "first")
        second = self.register(scl_xml(), "second")
        self.assert_same_article_registered_once(first, second)

    def test_text_without_authors_is_not_identified_without_the_body(self):
        first = self.register(scl_xml(authors=False), "first")
        second = self.register(self.get_psi_xml_without_body(authors=False), "second")
        self.assertEqual(second["event_status"], "created")
        self.assertNotEqual(first["v3"], second["v3"])

    def test_other_article_of_the_same_authors(self):
        # ex.: errata na mesma página do artigo
        first = self.register(scl_xml(), "first")
        second = self.register(
            self.get_psi_xml_without_body(title="Errata"), "second"
        )
        self.assertNotEqual(first["v3"], second["v3"])
