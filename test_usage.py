"""容量页的离线回归测试，不加载个人配置或连接集群。"""
import unittest
from unittest.mock import patch

import server


class UsageTests(unittest.TestCase):
    def setUp(self):
        cache = patch.dict(server._usage_cache, clear=True)
        cache.start()
        self.addCleanup(cache.stop)
        remote = patch.object(server, "remote", return_value=(0, "1\t.\0", ""))
        self.remote = remote.start()
        self.addCleanup(remote.stop)

    def test_full_listing_and_special_names(self):
        records = "".join(f"{i}\t./dir {i}\0" for i in range(30))
        records += "512\t./.测试\t目录\n\0" "1024\t.\0"
        self.remote.return_value = (0, records, "")
        data = server.usage_result()
        self.assertEqual(data["total"], 1024)
        self.assertEqual(len(data["rows"]), 31)
        self.assertEqual(data["rows"][0], {"name": ".测试\t目录\n", "bytes": 512})

    def test_cache_and_failed_update(self):
        self.assertIsNone(server.usage_result(mode="peek")["snapshot"])
        self.remote.assert_not_called()
        data = server.usage_result()
        self.assertEqual(server.usage_result(), data)
        self.remote.assert_called_once()
        with patch.object(server.time, "time", return_value=data["updated"] + 601):
            self.assertTrue(server.usage_result(mode="peek")["stale"])
            self.remote.return_value = (1, "0\t.\0", "scan failed")
            with self.assertRaisesRegex(RuntimeError, "scan failed"):
                server.usage_result()
            self.assertEqual(server.usage_result(mode="peek")["snapshot"], data)

    def test_refresh_and_independent_snapshots(self):
        server.usage_result()
        server.usage_result(mode="refresh")
        server.usage_result("nested/dir")
        self.remote.return_value = (0, "42\tsub/file name.pth\0", "")
        data = server.usage_result(files=True)
        self.assertEqual(data["rows"], [{"name": "sub/file name.pth", "bytes": 42}])
        self.assertEqual(server.usage_result()["rows"], [])
        self.assertEqual(self.remote.call_count, 4)

    def test_invalid_paths_never_scan(self):
        for path in ("/tmp", "..", "dir/../sibling", "a//b", "a/\0b", "a/."):
            with self.subTest(path=path), self.assertRaises(ValueError):
                server.usage_result(path)
        self.remote.assert_not_called()


if __name__ == "__main__":
    unittest.main()
