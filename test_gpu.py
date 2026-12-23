"""用模拟的 Slurm 输出验证 GPU 型号，不需要 SSH。"""
import unittest
from unittest.mock import patch

import server


class GPUModelTests(unittest.TestCase):
    def test_job_and_node_types(self):
        output = """@NODES
NodeName=n1 Gres=gpu:rtx3090:4(S:0-1) AllocTRES=gres/gpu=2
NodeName=n2 Gres=gpu:v100:2,gpu:rtx4090:1
NodeName=n3 Gres=gpu:2
@RUNNING
1|user|train|gres/gpu:rtx4090:1|n2|00:05|1
2|user|train|gres/gpu:2|n1|00:05|1
@PENDING
3|user|wait|gres/gpu:v100:1|00:00|Resources|1
@MINE
2|p|train|R|gres/gpu:2|00:05|n1
3|p|wait|PD|gres/gpu:v100:1|00:00|(Resources)
4|p|mixed|R|gres/gpu:1|00:05|n2
5|p|cpu|R|N/A|00:05|n1
6|p|untyped|R|gres/gpu:1|00:05|n3
7|p|multi|R|gres/gpu:1|00:05|n[1-2]
@END
"""
        with patch.object(server, "remote", return_value=(0, output, "")):
            data = server.Handler.api_gpu(None)
        self.assertEqual(data["summary"]["gpu_total"], 9)
        self.assertEqual(data["summary"]["gpu_used"], 2)
        typed, inferred = data["running"]
        self.assertEqual((typed["gpu_model"], typed["gpu_model_source"]), ("rtx4090", "job"))
        self.assertEqual((inferred["gpu_model"], inferred["gpu_model_source"]), ("rtx3090", "node"))
        self.assertEqual(data["mine"][0]["gpu_model"], inferred["gpu_model"])
        self.assertEqual(data["mine"][0]["gpus"], 2)
        self.assertEqual(data["mine"][3]["gpus"], 0)
        self.assertEqual(data["pending"][0]["gpu_requested_model"], "v100")
        for job in data["pending"] + data["mine"][1:]:
            self.assertEqual(job["gpu_model"], "")


if __name__ == "__main__":
    unittest.main()
