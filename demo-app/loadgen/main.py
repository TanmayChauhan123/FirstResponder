"""Open-loop load generator: ~RATE requests/second against the gateway."""
import asyncio
import os
import random
import time

import httpx

RATE = float(os.getenv("RATE", "10"))
URL = os.getenv("GATEWAY_URL", "http://gateway:8000")


async def main() -> None:
    limits = httpx.Limits(max_connections=300)
    async with httpx.AsyncClient(base_url=URL, timeout=10, limits=limits) as client:
        while True:  # wait for the gateway
            try:
                await client.get("/health")
                break
            except httpx.HTTPError:
                await asyncio.sleep(1)

        async def one() -> None:
            try:
                if random.random() < 0.8:
                    await client.post("/checkout")
                else:
                    await client.get("/products")
            except httpx.HTTPError:
                pass

        tasks: set[asyncio.Task] = set()
        next_t = time.monotonic()
        while True:
            t = asyncio.create_task(one())
            tasks.add(t)
            t.add_done_callback(tasks.discard)
            next_t += 1 / RATE
            await asyncio.sleep(max(0.0, next_t - time.monotonic()))


if __name__ == "__main__":
    asyncio.run(main())