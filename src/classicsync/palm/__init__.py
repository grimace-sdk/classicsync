import asyncio
from contextlib import asynccontextmanager

from ..link.transport import open_transport
from .dlp import DatabaseInfo, DlpClient, DlpCommand, DlpError, DlpStatus, SysInfo, UserInfo
from .netsync import NetSyncError, NetSyncLink
from .serial import LISTEN_BAUD, PadpError, PadpLink
from .usb import PalmUsbTransport, wait_for_palm


@asynccontextmanager
async def palm_usb_session(wait=None):
    transport = PalmUsbTransport(await wait_for_palm(wait))
    await transport.open()
    try:
        link = NetSyncLink(transport)
        await link.accept()
        yield DlpClient(link)
    finally:
        await transport.close()


@asynccontextmanager
async def palm_serial_session(port, wait=None, baud=None):
    transport = open_transport(port, LISTEN_BAUD)
    await transport.open()
    try:
        link = PadpLink(transport, baud)
        try:
            await link.accept(wait)
        except asyncio.TimeoutError:
            raise TimeoutError(f"no Palm handheld called on {port}; press the HotSync button on the cradle") from None
        yield DlpClient(link)
    finally:
        await transport.close()


def palm_session(port=None, wait=None, baud=None):
    if port:
        return palm_serial_session(port, wait, baud)
    return palm_usb_session(wait)


__all__ = ["DatabaseInfo", "DlpClient", "DlpCommand", "DlpError", "DlpStatus", "NetSyncError", "NetSyncLink", "PadpError",
           "PadpLink", "PalmUsbTransport", "SysInfo", "UserInfo", "palm_serial_session", "palm_session", "palm_usb_session",
           "wait_for_palm"]
