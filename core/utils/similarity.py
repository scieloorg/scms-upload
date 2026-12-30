from difflib import SequenceMatcher


def is_similar(str1, str2, min_ratio=0.7):
    return SequenceMatcher(None, str1, str2).ratio() > min_ratio


def how_similar(str1, str2):
    return SequenceMatcher(None, str1, str2).ratio()


def get_alphanumeric(text):
    """
    Somente as letras e os números do texto, em minúsculas: a comparação não
    depende de espaços, pontuação e marcação (ex.: texto extraído de XML)
    """
    return "".join(char for char in (text or "").lower() if char.isalnum())


def has_excerpt(text, excerpt, chunk_size=30, min_chunks=4, min_rate=0.75):
    """
    Indica se o texto contém o trecho (excerpt), em qualquer posição.

    O trecho é dividido em partes de chunk_size caracteres, procuradas no
    texto; basta encontrar min_rate delas, para tolerar pequenas diferenças
    (ex.: correção de digitação). Trecho com menos de min_chunks partes é
    curto demais para identificar o texto: retorna False.
    """
    excerpt = get_alphanumeric(excerpt)
    chunks = [
        excerpt[start : start + chunk_size]
        for start in range(0, len(excerpt) - chunk_size + 1, chunk_size)
    ]
    if len(chunks) < min_chunks:
        return False
    text = get_alphanumeric(text)
    found = sum(chunk in text for chunk in chunks)
    return found / len(chunks) >= min_rate
