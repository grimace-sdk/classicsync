SECTORS_PER_READ = 32
TOTAL_SECTORS = 32768


async def dump_nand(wil, output, progress=None, cancelled=None):
    handle = await wil.nand_open()
    try:
        geometry = await wil.nand_get_info(handle)
        with open(output, "wb") as file:
            for sector in range(0, TOTAL_SECTORS, SECTORS_PER_READ):
                if cancelled and cancelled():
                    return None
                count = min(SECTORS_PER_READ, TOTAL_SECTORS - sector)
                file.write(await wil.nand_read_sectors(handle, sector, count))
                if progress:
                    progress(sector + count, TOTAL_SECTORS)
    finally:
        await wil.nand_close(handle)
    return geometry
