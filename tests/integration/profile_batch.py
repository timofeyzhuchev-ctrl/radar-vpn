"""PYTHONPATH=.:tests python tests/integration/profile_batch.py

Use a disposable Redis instance with the isolated test provider and probes.
"""

import asyncio
import secrets
import unittest

from test_individual import Individual


class Batch(Individual):
    async def test_batch(self):
        devices = [secrets.token_hex(36) for _ in range(12)]
        results = await asyncio.gather(*(self.call(k) for k in devices))

        def credentials(response):
            self.assertEqual(response.status_code, 200)
            result = response.json()
            self.assertEqual(result["phase"], "active")
            return {s["node"]["auth"] for s in result["servers"]}

        ids = [credentials(result) for result in results]
        self.assertTrue(all(len(group) == 1 for group in ids))
        self.assertEqual(len(set.union(*ids)), len(devices))
        self.assertEqual(len(self.sent), len(devices))
        # Keep every burst within the service's global in-flight limit.
        for start in range(0, len(devices), 3):
            burst = await asyncio.gather(*(
                self.call(k) for k in devices[start:start+3] for _ in range(4)
            ))
            for i, response in enumerate(burst):
                self.assertIn(response.json()["phase"], ("checking", "active"))
                if response.json()["phase"] == "active":
                    self.assertEqual(credentials(response), ids[start + i // 4])
        for i, key in enumerate(devices):
            self.assertEqual(credentials(await self.call(key, "status")), ids[i])
        self.assertEqual(len(self.sent), len(devices))


if __name__ == "__main__":
    unittest.main(defaultTest="Batch.test_batch")
