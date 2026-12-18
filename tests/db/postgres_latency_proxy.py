"""Add one-way TCP latency to a local Postgres connection for manual tests."""

import argparse
import asyncio
from functools import partial


async def _relay(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, latency: float
) -> None:
    while data := await reader.read(65536):
        await asyncio.sleep(latency)
        writer.write(data)
        await writer.drain()


async def _proxy(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    target_port: int,
    latency: float,
) -> None:
    try:
        server_reader, server_writer = await asyncio.open_connection(
            "127.0.0.1", target_port
        )
        try:
            relays = [
                asyncio.create_task(_relay(client_reader, server_writer, latency)),
                asyncio.create_task(_relay(server_reader, client_writer, latency)),
            ]
            try:
                await asyncio.wait(relays, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for relay in relays:
                    relay.cancel()
                await asyncio.gather(*relays, return_exceptions=True)
        finally:
            server_writer.close()
            await server_writer.wait_closed()
    finally:
        client_writer.close()
        await client_writer.wait_closed()


async def _serve(listen_port: int, target_port: int, latency: float) -> None:
    server = await asyncio.start_server(
        partial(_proxy, target_port=target_port, latency=latency),
        "127.0.0.1",
        listen_port,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--target-port", type=int, required=True)
    parser.add_argument("--latency-ms", type=float, default=150)
    args = parser.parse_args()
    asyncio.run(_serve(args.listen_port, args.target_port, args.latency_ms / 1000))


if __name__ == "__main__":
    main()
