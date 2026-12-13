"""
Meses de publicação do fascículo a partir dos dados do core.

A API de fascículos do core informa:
- season: texto livre com o(s) mês(es) abreviado(s), ex.: "Jan-Abr.",
  "Jan./Mar.", "Sep", "Dec", "Winter"
- month: mês com 2 dígitos extraído da data do fascículo, ex.: "03", "00"

O opac_5 recebe os meses no payload do fascículo como
"publication_months": {"range": [mês inicial, mês final]}.
"""

import re
import unicodedata

# chaves: 3 primeiras letras (sem acento) do mês em pt, es, en e fr
MONTH_ABBREVIATIONS = {
    "jan": 1,
    "ene": 1,
    "fev": 2,
    "feb": 2,
    "mar": 3,
    "abr": 4,
    "apr": 4,
    "avr": 4,
    "mai": 5,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "aug": 8,
    "aou": 8,
    "set": 9,
    "sep": 9,
    "out": 10,
    "oct": 10,
    "nov": 11,
    "dez": 12,
    "dic": 12,
    "dec": 12,
}

# francês: "juin" (6) e "juil" (7) têm as mesmas 3 primeiras letras
FRENCH_JUNE_JULY = {"juin": 6, "juil": 7}


def _remove_accents(text):
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(c)
    )


def _get_month_number(token):
    """
    Retorna o número do mês (1-12) de um token ("Jan", "fév", "03")
    ou None se o token não representar um mês.
    """
    if token.isdigit():
        number = int(token)
        if 1 <= number <= 12:
            return number
        return None
    token = _remove_accents(token).lower()
    if token[:4] in FRENCH_JUNE_JULY:
        return FRENCH_JUNE_JULY[token[:4]]
    return MONTH_ABBREVIATIONS.get(token[:3])


def get_months_from_season(season):
    """
    Retorna (mês inicial, mês final) de um texto como "Jan-Abr.",
    "Jan./Mar." ou "Sep", ou (None, None) se não houver mês reconhecido.
    """
    if not season:
        return None, None
    months = [
        number
        for number in (
            _get_month_number(token)
            for token in re.split(r"[^\w]+", str(season))
            if token
        )
        if number
    ]
    if not months:
        return None, None
    return months[0], months[-1]


def get_publication_months(season=None, month=None):
    """
    Retorna (mês inicial, mês final) do fascículo.

    season tem precedência porque informa o intervalo ("Jan-Mar");
    month (ex.: "03") é usado quando season não tem mês reconhecido.
    Retorna (None, None) quando nenhum dos dois informa um mês válido
    (ex.: month "00").
    """
    initial, final = get_months_from_season(season)
    if initial:
        return initial, final
    try:
        number = int(month)
    except (TypeError, ValueError):
        return None, None
    if 1 <= number <= 12:
        return number, number
    return None, None
