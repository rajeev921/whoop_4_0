import os
import unittest
from unittest.mock import patch

import localzone


class LocalZone(unittest.TestCase):
    def test_name(self):
        for env, link, name in (('America/New_York', '', 'America/New_York'),
                                (':Asia/Kolkata', '', 'Asia/Kolkata'),
                                ('', '/var/db/timezone/zoneinfo/Europe/Berlin', 'Europe/Berlin'),
                                ('', '/usr/share/zoneinfo/Asia/Tokyo', 'Asia/Tokyo'),
                                ('', '/etc/localtime', 'UTC'), ('nowhere/none', '', 'UTC'), ('../x', '', 'UTC')):
            with self.subTest(env=env, link=link), patch.dict(os.environ, TZ=env), \
                    patch.object(localzone.os.path, 'realpath', return_value=link):
                self.assertEqual(localzone.local_name(), name)
