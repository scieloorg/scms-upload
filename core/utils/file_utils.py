import logging
import os


def delete_files(file_path):
    """
    Apaga somente o arquivo indicado.

    Arquivos com nome parecido na mesma pasta não são apagados: o storage do
    Django acrescenta um sufixo (``nome_Ba7KXdi.zip``) quando o nome já está em
    uso, portanto podem ser de outro registro.
    """
    if not file_path:
        return
    try:
        os.unlink(file_path)
    except FileNotFoundError:
        pass
    except OSError as e:
        logging.exception(e)
