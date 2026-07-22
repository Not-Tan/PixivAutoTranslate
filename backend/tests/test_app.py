import unittest

from fastapi import HTTPException

from pixiv_translate.app import get_rendered_image, store


class RenderedImageEndpointTest(unittest.IsolatedAsyncioTestCase):
    async def test_returns_the_completed_png_artifact(self) -> None:
        job = store.create()
        job.rendered_image = b"\x89PNG\r\n\x1a\nrendered"

        response = await get_rendered_image(job.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.body, job.rendered_image)
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_pending_artifact_returns_conflict(self) -> None:
        job = store.create()

        with self.assertRaises(HTTPException) as raised:
            await get_rendered_image(job.id)

        self.assertEqual(raised.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
