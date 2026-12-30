from django.test import SimpleTestCase

from core.utils.similarity import get_alphanumeric, has_excerpt

TEXT = (
    "Este artigo discute a constituição do sujeito a partir do laço social, "
    "considerando as contribuições da psicanálise para a compreensão das "
    "relações entre o indivíduo e a cultura contemporânea."
)


class HasExcerptTest(SimpleTestCase):
    def test_get_alphanumeric(self):
        self.assertEqual(get_alphanumeric(" Laço 1, \n(social) "), "laço1social")
        self.assertEqual(get_alphanumeric(None), "")

    def test_excerpt_is_found_in_any_position(self):
        self.assertTrue(has_excerpt(f"Título Autores Resumo {TEXT} Fim", TEXT))

    def test_spaces_and_punctuation_are_ignored(self):
        self.assertTrue(has_excerpt(TEXT, TEXT.replace(",", " ;").upper()))

    def test_small_difference_is_tolerated(self):
        self.assertTrue(has_excerpt(TEXT, TEXT.replace("sujeito", "sujeto")))

    def test_other_text_is_not_found(self):
        other = (
            "Este número reúne trabalhos sobre a clínica em hospitais gerais e "
            "o papel da equipe multiprofissional no cuidado com os pacientes, "
            "além de duas resenhas e de uma entrevista."
        )
        self.assertFalse(has_excerpt(TEXT, other))

    def test_short_or_empty_excerpt_is_not_enough(self):
        self.assertFalse(has_excerpt(TEXT, "Este artigo discute"))
        self.assertFalse(has_excerpt(TEXT, ""))
        self.assertFalse(has_excerpt(TEXT, None))
        self.assertFalse(has_excerpt("", TEXT))
