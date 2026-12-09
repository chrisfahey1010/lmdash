"""Pinned, Apache-2.0 imported text models shared by native workspace gates.

The quantized repos and their Hugging Face model cards identify the upstream
HuggingFaceTB SmolLM2 Instruct models and the Apache-2.0 license. Neither file
is the guided Qwen starter, and the two fixtures are distinct checkpoints.
"""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

CONTEXT = 2048
MAX_TOKENS = 16
PROMPT = 'Reply with a short greeting.'


@dataclass(frozen=True)
class FixtureModel:
    repo: str
    revision: str
    filename: str
    size: int
    digest: str

    @property
    def url(self):
        return f'https://huggingface.co/{self.repo}/resolve/{self.revision}/{self.filename}?download=true'


MODELS = (
    FixtureModel('bartowski/SmolLM2-135M-Instruct-GGUF', '09816acd5d99df7be770d85ea30822623dab342c',
                 'SmolLM2-135M-Instruct-Q4_K_M.gguf', 105454432,
                 '2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d'),
    FixtureModel('bartowski/SmolLM2-360M-Instruct-GGUF', '7be6f65f1db715fe5dc5a4634c0d459b4eed42ec',
                 'SmolLM2-360M-Instruct-Q4_K_M.gguf', 270590880,
                 '2fa3f013dcdd7b99f9b237717fa0b12d75bbb89984cc1274be1471a465bac9c2'),
)


class _HubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if (url.scheme != 'https' or not url.hostname or url.port not in (None, 443)
                or url.username or url.password
                or not (url.hostname == 'huggingface.co' or url.hostname.endswith(('.huggingface.co', '.hf.co')))):
            raise ValueError('Fixture model was redirected outside the Hugging Face HTTPS distribution.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_models(directory: Path) -> list[Path]:
    directory.mkdir()
    opener = build_opener(ProxyHandler({}), _HubRedirect())
    paths = []
    for model in MODELS:
        path = directory / f'λ & %PATH% {model.filename}'
        pending = path.with_suffix('.part')
        digest = sha256()
        start = monotonic()
        size = 0
        try:
            with opener.open(Request(model.url, headers={'Accept-Encoding': 'identity'}), timeout=35) as response, pending.open('xb') as file:
                assert response.status == 200
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    assert size <= model.size and monotonic() - start < 360, 'Fixture download exceeded its bounds.'
                    digest.update(chunk)
                    file.write(chunk)
            assert size == model.size and digest.hexdigest() == model.digest, model.filename
            pending.rename(path)
        finally:
            pending.unlink(missing_ok=True)
        paths.append(path)
    return paths
