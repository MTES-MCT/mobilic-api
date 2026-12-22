from unittest import TestCase
from unittest.mock import patch, MagicMock

from app.helpers.siren import (
    SIREN_API_MAX_RETRIES_ON_RATE_LIMIT,
    SirenAPIClient,
    UnavailableSirenAPIError,
)


def _page_response(facilities, cursor, next_cursor, total):
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "header": {
            "curseur": cursor,
            "curseurSuivant": next_cursor,
            "total": total,
        },
        "etablissements": facilities,
    }
    return response


def _rate_limited_response(retry_after=None):
    response = MagicMock()
    response.status_code = 429
    response.headers = {"Retry-After": retry_after} if retry_after else {}
    response.json.return_value = {"error": "rate limited"}
    return response


class TestSirenAPIClientPagination(TestCase):
    def setUp(self):
        self.client = SirenAPIClient("dummy-api-key")

    @patch("app.helpers.siren.requests.get")
    def test_single_page_returns_all_facilities(self, mock_get):
        facilities = [{"siret": f"{i:014}"} for i in range(3)]
        mock_get.return_value = _page_response(
            facilities, cursor="*", next_cursor="*", total=3
        )

        info = self.client._request_siren_info("123456789")

        self.assertEqual(len(info["etablissements"]), 3)
        self.assertEqual(mock_get.call_count, 1)

    @patch("app.helpers.siren.requests.get")
    def test_facilities_beyond_first_page_are_returned(self, mock_get):
        # Reproduces card 2648/2763 : SIREN with more facilities than the
        # page size, the last ones (e.g. 39102934501031) were dropped.
        page_1 = [{"siret": f"{i:014}"} for i in range(1000)]
        page_2 = [{"siret": "39102934501031"}]
        mock_get.side_effect = [
            _page_response(page_1, cursor="*", next_cursor="abc", total=1001),
            _page_response(
                page_2, cursor="abc", next_cursor="abc", total=1001
            ),
        ]

        info = self.client._request_siren_info("391029345")

        self.assertEqual(len(info["etablissements"]), 1001)
        sirets = [f["siret"] for f in info["etablissements"]]
        self.assertIn("39102934501031", sirets)
        self.assertEqual(mock_get.call_count, 2)
        second_call_params = mock_get.call_args_list[1].kwargs["params"]
        self.assertEqual(second_call_params["curseur"], "abc")

    @patch("app.helpers.siren.requests.get")
    def test_pagination_stops_without_next_cursor(self, mock_get):
        mock_get.return_value = _page_response(
            [{"siret": "00000000000001"}],
            cursor="*",
            next_cursor=None,
            total=1,
        )

        info = self.client._request_siren_info("123456789")

        self.assertEqual(len(info["etablissements"]), 1)
        self.assertEqual(mock_get.call_count, 1)


class TestSirenAPIClientRateLimitRetry(TestCase):
    def setUp(self):
        self.client = SirenAPIClient("dummy-api-key")

    @patch("app.helpers.siren.requests.get")
    def test_rate_limit_without_retry_flag_raises_immediately(self, mock_get):
        mock_get.return_value = _rate_limited_response()

        with self.assertRaises(UnavailableSirenAPIError):
            self.client._request_siren_info(
                "123456789", retry_on_rate_limit=False
            )

        self.assertEqual(mock_get.call_count, 1)

    @patch("app.helpers.siren.time.sleep")
    @patch("app.helpers.siren.requests.get")
    def test_rate_limit_with_retry_flag_retries_then_succeeds(
        self, mock_get, mock_sleep
    ):
        mock_get.side_effect = [
            _rate_limited_response(),
            _page_response(
                [{"siret": "00000000000001"}],
                cursor="*",
                next_cursor=None,
                total=1,
            ),
        ]

        info = self.client._request_siren_info(
            "123456789", retry_on_rate_limit=True
        )

        self.assertEqual(len(info["etablissements"]), 1)
        self.assertEqual(mock_get.call_count, 2)
        mock_sleep.assert_any_call(60)

    @patch("app.helpers.siren.time.sleep")
    @patch("app.helpers.siren.requests.get")
    def test_rate_limit_exhausts_retries_then_raises(
        self, mock_get, mock_sleep
    ):
        mock_get.return_value = _rate_limited_response()

        with self.assertRaises(UnavailableSirenAPIError):
            self.client._request_siren_info(
                "123456789", retry_on_rate_limit=True
            )

        self.assertEqual(
            mock_get.call_count, SIREN_API_MAX_RETRIES_ON_RATE_LIMIT + 1
        )

    @patch("app.helpers.siren.time.sleep")
    @patch("app.helpers.siren.requests.get")
    def test_retry_after_header_overrides_fallback_wait(
        self, mock_get, mock_sleep
    ):
        mock_get.side_effect = [
            _rate_limited_response(retry_after="5"),
            _page_response(
                [{"siret": "00000000000001"}],
                cursor="*",
                next_cursor=None,
                total=1,
            ),
        ]

        self.client._request_siren_info("123456789", retry_on_rate_limit=True)

        mock_sleep.assert_any_call(5.0)
