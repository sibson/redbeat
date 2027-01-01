"""Forward localhost ports to port - 100, adding a fixed delay to every round trip."""

import argparse
import asyncio
from contextlib import suppress


async def pump(reader, writer, delay):
    loop = asyncio.get_running_loop()
    with suppress(ConnectionError):
        while data := await reader.read(65536):
            loop.call_later(delay, writer.write, data)
    loop.call_later(delay, writer.close)


async def serve(port, delay):
    async def connect(reader, writer):
        upstream_reader, upstream_writer = await asyncio.open_connection('127.0.0.1', port - 100)
        # the whole delay goes on the request, so a reply costs nothing extra
        await asyncio.gather(pump(reader, upstream_writer, delay), pump(upstream_reader, writer, 0))

    server = await asyncio.start_server(connect, '127.0.0.1', port)
    await server.serve_forever()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rtt-ms', type=float, required=True)
    parser.add_argument('ports', type=int, nargs='+')
    options = parser.parse_args()
    await asyncio.gather(*(serve(port, options.rtt_ms / 1000) for port in options.ports))


if __name__ == '__main__':
    with suppress(KeyboardInterrupt):
        asyncio.run(main())
