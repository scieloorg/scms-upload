"""
Comparação do corpo do registro com o do XML de entrada.

O mesmo artigo pode ter o corpo diferente em cada coleção: com ou sem a página
de rosto, ou ausente em uma delas. Este módulo revê o resultado de
query_params.compare() quando o registro foi reprovado e o motivo pode ser
somente o corpo.
"""

from core.utils.similarity import has_excerpt

BODY_LABELS = ("body_fragment", "body_fragment_fingerprint")
IDENTITY_LABELS = ("article_titles", "surnames")


def replace_body_items(response, body_item):
    """
    Resultado de compare() com os itens do corpo trocados por body_item
    """
    items = [
        {"label": item["label"], **body_item}
        if item["label"] in BODY_LABELS and not item.get("ignored")
        else item
        for item in response["items"]
    ]
    scores = [item["score"] for item in items if not item.get("ignored")]
    total_score = float(sum(scores))
    return {
        "items": items,
        "total_score": total_score,
        "percentual_score": total_score / len(scores) if scores else 0.0,
    }


def get_response_with_same_body(response):
    """
    Resultado de compare() considerando iguais os corpos dos dois documentos
    """
    return replace_body_items(response, {"score": 1, "same_body_excerpt": True})


def get_response_without_body(response):
    """
    Resultado de compare() sem considerar o corpo dos documentos
    """
    return replace_body_items(response, {"score": 1.0, "ignored": True})


def has_same_titles_and_authors(response, min_rate):
    """
    Indica se os títulos e também os sobrenomes, cada um por si, atingem a nota
    mínima: na média, os mesmos autores compensariam o título diferente
    (ex.: errata ou outro artigo dos mesmos autores)
    """
    scores = {item["label"]: item["score"] for item in response["items"]}
    return all(scores.get(label, 0) > min_rate for label in IDENTITY_LABELS)


def has_same_body(registered_item, registered_fragment, xml_with_pre):
    """
    Indica se o início do corpo de um dos documentos está no corpo do outro

    O mesmo artigo pode ter o início do corpo diferente em cada coleção,
    por exemplo, se a página de rosto (título, autores, resumos) está no
    corpo de um XML e foi retirada do outro.

    O XML registrado é lido somente se o início do corpo registrado não
    está no XML de entrada.
    """
    return has_excerpt(xml_with_pre.body_text, registered_fragment) or has_excerpt(
        registered_item.get_body_text(), xml_with_pre.body_fragment
    )


def review_body_items(
    response, registered_item, registered_fragment, xml_with_pre, min_rate
):
    """
    Revê o resultado de compare() que reprovou o registro: se foi somente por
    causa do corpo, verifica se os corpos são do mesmo texto (ver has_same_body)

    Como lê o XML registrado, a verificação é feita somente se muda o
    resultado: os demais dados (títulos, autores etc.) têm que ser
    suficientes para aprovar o registro, uma vez confirmado o corpo.

    Se o XML de entrada não tem corpo, não há o que comparar: valem os demais
    dados, como já ocorre se é o registro que não tem corpo (ver
    PidProviderXML.data_to_compare). Mas títulos e autores têm que estar nos
    dois e ser similares (ver has_same_titles_and_authors), pois sem o corpo os
    textos sem autores (ex.: "Editorial") não se distinguem.
    """
    if not registered_fragment:
        return response
    if not xml_with_pre.body_fragment:
        if has_same_titles_and_authors(response, min_rate):
            return get_response_without_body(response)
        return response
    same_body_response = get_response_with_same_body(response)
    if same_body_response["percentual_score"] > min_rate and has_same_body(
        registered_item, registered_fragment, xml_with_pre
    ):
        return same_body_response
    return response
