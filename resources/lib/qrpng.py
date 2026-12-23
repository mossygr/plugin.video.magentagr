"""Write a QR matrix as a plain PNG, without extra image libraries."""
import struct
import zlib


def png(matrix, scale=12, quiet=4):
    side = len(matrix) + 2 * quiet
    blank = [0] * side
    rows = [blank] * quiet + [[0] * quiet + [int(x) for x in row] + [0] * quiet for row in matrix] + [blank] * quiet
    data = b''.join((b'\0' + b''.join((b'\0' if x else b'\xff') * scale for x in row)) * scale for row in rows)

    def chunk(kind, body):
        return struct.pack('!I', len(body)) + kind + body + struct.pack('!I', zlib.crc32(kind + body))
    size = side * scale
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', size, size, 8, 0, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(data, 9)) + chunk(b'IEND', b''))
