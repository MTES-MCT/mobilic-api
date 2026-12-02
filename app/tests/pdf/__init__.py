import os
import re
import time

from pypdf import PdfReader

PDF_OUTPUT_DIR_ENV = "PDF_OUTPUT_DIR"


class PdfTestMixin:
    """Helpers for tests that generate real PDF documents.

    Set the PDF_OUTPUT_DIR environment variable to keep a copy of each
    generated PDF, so that a human can check its layout (the CI stores
    that folder as a build artifact).
    """

    def setUp(self):
        # The app reads naive datetimes in the process timezone: run in UTC,
        # like the CI and production, so that printed times do not depend on
        # the machine running the tests.
        self._previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        if self._previous_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._previous_tz
        time.tzset()

    def read_pdf(self, pdf, name):
        """Save the PDF if requested, then return its pages and its text.

        The text is whitespace-normalized so that assertions do not depend
        on how the PDF engine splits lines.
        """
        content = pdf.getvalue()
        self.assertTrue(
            content.startswith(b"%PDF-"), f"{name} is not a PDF document"
        )
        self._save_pdf(content, name)

        pdf.seek(0)
        reader = PdfReader(pdf)
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        return reader.pages, re.sub(r"\s+", " ", text)

    def assert_contains_all(self, text, expected_values):
        missing = [value for value in expected_values if value not in text]
        self.assertFalse(
            missing, f"Missing from the PDF text: {missing}\nText: {text}"
        )

    @staticmethod
    def font_names(pages):
        """Names of the fonts used by the pages, without subset prefix."""
        names = set()
        for page in pages:
            fonts = page.get("/Resources", {}).get("/Font", {})
            for font in fonts.values():
                base_font = str(font.get_object().get("/BaseFont", ""))
                names.add(base_font.split("+")[-1].lstrip("/"))
        return names

    @staticmethod
    def _save_pdf(content, name):
        output_dir = os.environ.get(PDF_OUTPUT_DIR_ENV)
        if not output_dir:
            return
        os.makedirs(output_dir, exist_ok=True)
        with open(os.path.join(output_dir, f"{name}.pdf"), "wb") as f:
            f.write(content)
