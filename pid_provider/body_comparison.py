"""
Comparação do corpo do registro com o do XML de entrada.

O mesmo artigo pode ter o corpo diferente em cada coleção: com ou sem a página
de rosto. Este módulo revê o resultado de
query_params.compare() quando o registro foi reprovado e o motivo pode ser
somente o corpo.
"""

from core.utils.similarity import has_excerpt

BODY_LABELS = ("body_fragment", "body_fragment_fingerprint")


def get_response_with_same_body(response):
    """
    Resultado de compare() considerando iguais os corpos dos dois documentos
    """
    items = [
        {"label": item["label"], "score": 1, "same_body_excerpt": True}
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
    """
    if not registered_fragment:
        return response
    same_body_response = get_response_with_same_body(response)
    if same_body_response["percentual_score"] > min_rate and has_same_body(
        registered_item, registered_fragment, xml_with_pre
    ):
        return same_body_response
    return response
