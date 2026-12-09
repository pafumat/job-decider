import unittest
from unittest.mock import patch

import app


class Startup(unittest.TestCase):
    def test_public_portfolio_app_binds_only_to_loopback(self):
        with patch.object(app.profiles, 'upgrade_all'), patch.object(app, 'ThreadingHTTPServer') as server:
            app.main()
        server.assert_called_once_with(('127.0.0.1', app.PORT), app.Handler)
        server.return_value.__enter__.return_value.serve_forever.assert_called_once_with()
