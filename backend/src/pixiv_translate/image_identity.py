"""Conservative identity for Pixiv's full artwork pages (not thumbnails)."""
from dataclasses import dataclass
import re
from urllib.parse import urlparse


_ARTWORK_PATH = re.compile(
    r"^/(?:(c/[^/]+)/)?(?:img-original|img-master)/img/"
    r"(?P<revision>(?:[0-9]{4}/)(?:[0-9]{2}/){5})"
    r"(?P<work>[1-9][0-9]{0,19})_p(?P<page>[0-9]{1,4})"
    r"(?:_master[0-9]+)?\.(?:png|jpe?g|webp|gif)$", re.I
)


@dataclass(frozen=True)
class ArtworkIdentity:
    work: str
    page: int
    revision: str
    transform: str
    path: str

    @property
    def key(self) -> tuple[str, int, str]:
        return self.work, self.page, self.revision


def artwork_identity(source_url: str | None) -> ArtworkIdentity | None:
    if not isinstance(source_url, str):
        return None
    try:
        url = urlparse(source_url)
        if url.scheme != "https" or url.hostname != "i.pximg.net" or url.username or url.password or url.port:
            return None
        match = _ARTWORK_PATH.fullmatch(url.path)
        if match is None:
            return None
        return ArtworkIdentity(match["work"], int(match["page"]), match["revision"], match[1] or "", url.path)
    except ValueError:
        return None
