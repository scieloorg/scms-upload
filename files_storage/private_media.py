"""
Armazenamento de arquivos de acesso restrito: em bucket privado do MinIO, se
houver uma MinioConfiguration com o nome indicado; senão, em disco, como os
demais arquivos.
"""

import json
import os
from contextlib import contextmanager
from datetime import timedelta
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from time import monotonic

import urllib3
from django.core.files.base import File
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible

from files_storage.minio import MinioStorage, get_mimetype
from files_storage.models import MinioConfiguration

# tempo em que a configuração lida do banco é reusada
CONFIG_TTL_SECONDS = 60
URL_EXPIRES = timedelta(minutes=10)
MAX_MEMORY_SIZE = 5 * 1024 * 1024


class PrivateStorageError(Exception): ...


def _get_http_client():
    return urllib3.PoolManager(
        timeout=urllib3.Timeout(connect=5, read=60),
        retries=urllib3.Retry(total=2, backoff_factor=0.5),
    )


def is_public_policy(policy):
    """Indica se a política do bucket permite acesso sem identificação"""
    statements = json.loads(policy).get("Statement") or []
    if isinstance(statements, dict):
        statements = [statements]
    for item in statements:
        principal = item.get("Principal")
        if isinstance(principal, dict):
            principal = principal.get("AWS")
        if item.get("Effect") == "Allow" and "*" in (principal or []):
            return True
    return False


def get_private_minio(config_name):
    """
    MinioStorage do bucket privado ou None, se não há configuração com esse
    nome. Não usa outra configuração no lugar, pois pode ser a de um bucket
    público.
    """
    config = MinioConfiguration.get(config_name)
    if not config or not config.host:
        return None
    for other in MinioConfiguration.objects.exclude(pk=config.pk):
        if (other.host, other.minio_bucket) == (config.host, config.minio_bucket):
            raise PrivateStorageError(
                f"MinioConfiguration {config_name} must have its own bucket: "
                f"{config.minio_bucket} is also used by {other.name}"
            )
    return MinioStorage(
        **config.kwargs, minio_http_client=_get_http_client(), public=False
    )


@deconstructible(path="files_storage.private_media.PrivateMediaStorage")
class PrivateMediaStorage(FileSystemStorage):
    """
    Grava no bucket privado, se configurado. Lê do disco e, se o arquivo não
    estiver lá, do bucket: os arquivos gravados antes da configuração
    continuam disponíveis.
    """

    def __init__(self, config_name, **kwargs):
        super().__init__(**kwargs)
        self.config_name = config_name
        self._minio = None
        self._minio_expires = 0
        self._checked_bucket = None

    def get_minio(self):
        if monotonic() >= self._minio_expires:
            self._minio = get_private_minio(self.config_name)
            self._checked_bucket = None
            self._minio_expires = monotonic() + CONFIG_TTL_SECONDS
        return self._minio

    def _ensure_private_bucket(self, minio):
        """Cria o bucket, se não existe, e recusa o que tem acesso público"""
        if self._checked_bucket == minio.bucket:
            return
        policy = minio.get_or_create_bucket_policy()
        if policy and is_public_policy(policy):
            raise PrivateStorageError(
                f"Bucket {minio.bucket} is public. Use a private one in "
                f"MinioConfiguration {self.config_name}"
            )
        self._checked_bucket = minio.bucket

    def exists_on_disk(self, name):
        return super().exists(name)

    def _stat(self, name):
        minio = self.get_minio()
        return minio and minio.stat(name)

    def _save(self, name, content):
        minio = self.get_minio()
        if not minio:
            return super()._save(name, content)
        self._ensure_private_bucket(minio)
        with TemporaryDirectory() as dirname:
            path = os.path.join(dirname, "content")
            with open(path, "wb") as fp:
                for chunk in content.chunks():
                    fp.write(chunk)
            minio.fput(path, name, get_mimetype(name))
        return name

    def _open(self, name, mode="rb"):
        if self.exists_on_disk(name) or not self._stat(name):
            return super()._open(name, mode)
        if "r" not in mode or "+" in mode:
            raise ValueError("Files in the private bucket are read-only")
        fp = SpooledTemporaryFile(max_size=MAX_MEMORY_SIZE)
        self.get_minio().read_into(name, fp)
        fp.seek(0)
        return File(fp, name)

    def exists(self, name):
        return self.exists_on_disk(name) or bool(self._stat(name))

    def size(self, name):
        if self.exists_on_disk(name):
            return super().size(name)
        stat = self._stat(name)
        return stat.size if stat else super().size(name)

    def delete(self, name):
        super().delete(name)
        minio = self.get_minio()
        if minio:
            minio.delete(name)

    def url(self, name):
        """Endereço temporário, se o arquivo está no bucket privado"""
        if not self.exists_on_disk(name) and self._stat(name):
            return self.get_minio().get_temporary_url(name, URL_EXPIRES)
        return super().url(name)

    def move_to_bucket(self, name):
        """
        Leva o arquivo do disco para o bucket. O do disco só é apagado depois
        de conferir o tamanho da cópia. Retorna o total de bytes.
        """
        minio = self.get_minio()
        if not minio or not self.exists_on_disk(name):
            return 0
        self._ensure_private_bucket(minio)
        size = super().size(name)
        minio.fput(self.path(name), name)
        stat = minio.stat(name)
        if not stat or stat.size != size:
            raise PrivateStorageError(f"Unable to copy {name} to {minio.bucket}")
        super().delete(name)
        return size


@contextmanager
def local_file_path(field_file):
    """
    Caminho do arquivo em disco, para quem precisa dele. Se o arquivo está no
    bucket, usa uma cópia temporária, com o mesmo nome, apagada no final.
    """
    storage = field_file.storage
    if not isinstance(storage, PrivateMediaStorage) or storage.exists_on_disk(
        field_file.name
    ):
        yield field_file.path
        return
    minio = storage.get_minio()
    if not minio:
        yield field_file.path
        return
    with TemporaryDirectory() as dirname:
        path = os.path.join(dirname, os.path.basename(field_file.name))
        minio.fget(field_file.name, path)
        yield path
