"""Asynchronous image previews shared across transcript refreshes."""

from collections import OrderedDict
from io import BytesIO

from PIL import Image
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from shiboken6 import isValid

from torrentlinker.assistant.images import fetch_image, image_url
from torrentlinker.gui.tasks import run_in_background
from torrentlinker.upload_assets import inline_image


class ChatImages(QObject):
    ready = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.images: OrderedDict[str, QImage | None] = OrderedDict()
        self.pending: set[str] = set()

    def request(self, url: str) -> QImage | None:
        if url in self.images:
            self.images.move_to_end(url)
            return self.images[url]
        inline = inline_image(url)
        if url in self.pending or not (inline or image_url(url)):
            return None
        self.pending.add(url)

        def finished(preview):
            if not isValid(self):
                return
            image = None
            if preview is not None:
                pixels, width, height = preview
                image = QImage(
                    pixels, width, height, width * 4, QImage.Format.Format_RGBA8888
                ).copy()
            self.pending.discard(url)
            self.images[url] = image
            while len(self.images) > 32:
                self.images.popitem(last=False)
            self.ready.emit(url, image)

        def load():
            # Qt may already be loading image plugins while laying out the transcript.
            # Decode independently on the worker and deliver owned pixels to the GUI.
            data = inline[0] if inline else fetch_image(url)[0]
            with Image.open(BytesIO(data), formats=("PNG", "JPEG", "GIF", "WEBP")) as source:
                if source.width * source.height > 40_000_000:
                    raise ValueError("Image dimensions exceed preview limit")
                side = max(source.size)
                size = tuple(max(1, round(360 * n / side)) for n in source.size)
                image = source.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
                return image.tobytes(), image.width, image.height

        run_in_background(load, finished, lambda error: finished(None))
        return None
