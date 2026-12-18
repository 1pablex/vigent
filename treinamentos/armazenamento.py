"""Armazenamento privado das imagens dos cursos no Cloudinary (produção).

As imagens são enviadas com o tipo de entrega "authenticated": a URL comum não abre o
arquivo, só a URL assinada com a API secret, que fica no servidor. O navegador nunca recebe
o endereço do Cloudinary: as telas usam as rotas autenticadas de treinamentos/views.py, que
leem o arquivo por aqui (default_storage) e checam a permissão antes de responder.

Arquivos antigos, enviados como "upload" (públicos), continuam sendo lidos até a migração
(manage.py tornar_midia_privada --confirmar): se a versão privada não existe, a leitura
tenta a pública.

Este módulo só é carregado quando CLOUDINARY_URL existe (ver STORAGES em config/settings.py).
"""
import os

import cloudinary
import cloudinary.uploader
import requests
from cloudinary_storage.storage import MediaCloudinaryStorage
from django.core.files.base import ContentFile

PRIVADO = "authenticated"
PUBLICO = "upload"


class MidiaPrivadaCloudinary(MediaCloudinaryStorage):

    def public_id(self, name):
        return self._prepend_prefix(self._normalise_name(name))

    def url_assinada(self, name, tipo=PRIVADO):
        """URL de leitura usada só no servidor; nunca vai para o HTML."""
        recurso = cloudinary.CloudinaryResource(
            self.public_id(name), type=tipo, default_resource_type=self._get_resource_type(name))
        return recurso.build_url(sign_url=True)

    def _baixar(self, name, metodo):
        """Pede a versão privada e, se ela ainda não existe, a pública (arquivo antigo)."""
        resposta = None
        for tipo in (PRIVADO, PUBLICO):
            resposta = metodo(self.url_assinada(name, tipo), timeout=15)
            if resposta.status_code != 404:
                break
        return resposta

    def _open(self, name, mode="rb"):
        resposta = self._baixar(name, requests.get)
        if resposta.status_code == 404:
            raise FileNotFoundError(name)
        resposta.raise_for_status()
        arquivo = ContentFile(resposta.content)
        arquivo.name = name
        arquivo.mode = mode
        return arquivo

    def exists(self, name):
        resposta = self._baixar(name, requests.head)
        if resposta.status_code == 404:
            return False
        resposta.raise_for_status()
        return True

    def size(self, name):
        resposta = self._baixar(name, requests.head)
        if resposta.status_code == 200:
            return int(resposta.headers["content-length"])
        return None

    def _upload(self, name, content):
        opcoes = {"use_filename": True, "resource_type": self._get_resource_type(name),
                  "tags": self.TAG, "type": PRIVADO}
        pasta = os.path.dirname(name)
        if pasta:
            opcoes["folder"] = pasta
        return cloudinary.uploader.upload(content, **opcoes)

    def delete(self, name):
        for tipo in (PRIVADO, PUBLICO):
            resposta = cloudinary.uploader.destroy(
                self.public_id(name), invalidate=True, type=tipo,
                resource_type=self._get_resource_type(name))
            if resposta.get("result") == "ok":
                return True
        return False

    def url(self, name):
        """Sem assinatura: não abre um arquivo privado. As telas usam as rotas do Vigent."""
        return cloudinary.CloudinaryResource(
            self.public_id(name), type=PRIVADO,
            default_resource_type=self._get_resource_type(name)).build_url()

    def tornar_privado(self, name):
        """Troca o tipo de entrega de um arquivo antigo de "upload" para "authenticated".

        Devolve "migrado", "ja_privado" ou "nao_encontrado". Usado só pelo comando
        tornar_midia_privada, que roda manualmente.
        """
        public_id = self.public_id(name)
        try:
            cloudinary.uploader.rename(public_id, public_id, type=PUBLICO, to_type=PRIVADO,
                                       invalidate=True,
                                       resource_type=self._get_resource_type(name))
            return "migrado"
        except cloudinary.exceptions.NotFound:
            if requests.head(self.url_assinada(name, PRIVADO), timeout=15).status_code == 200:
                return "ja_privado"
            return "nao_encontrado"
