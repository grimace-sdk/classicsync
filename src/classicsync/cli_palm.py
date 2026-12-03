import posixpath
import sys
from pathlib import Path

from .cli_sync import print_progress
from .gui.settings import Settings
from .i18n import _, ngettext
from .palm import palm_usb_session
from .palm.backup import backup_handheld
from .palm.card import (
    card_path, card_volumes, choose_volume, delete_path, find_files, install_to_card, list_directory, read_file, write_file,
)
from .palm.ereader import build_ereader
from .formats.ereader import build_ebook
from .formats.pdb import write_pdb
from .formats.plucker import COMPRESSION_DOC, COMPRESSION_ZLIB
from .palm.install import InstallError, install_files, load_installables
from .palm.plucker import build_plucker
from .palm.sync import create_palm_partnership, find_palm_partnership, synchronize_handheld
from .palm.users import new_identifier, set_user
from .sync import FIRST_SYNC_CHOICES, FIRST_SYNC_COMBINE

DEFAULT_WAIT = 60.0


def describe_user(user):
    if not user.synced:
        return _("none (this handheld has never been synchronized)")
    last = user.last_sync.strftime("%Y-%m-%d %H:%M") if user.last_sync else _("never")
    return _("{name} (ID {user_id:#x}, last synchronized {last})").format(name=user.name, user_id=user.user_id, last=last)


def describe_database(database):
    flags = [_("resource") if database.is_resource else _("records")]
    if not database.in_ram:
        flags.append("ROM")
    modified = database.modified.strftime("%Y-%m-%d") if database.modified else "-"
    return f"  {database.name:<32} {database.type} {database.creator}  {modified}  {', '.join(flags)}"


def waiting():
    print(_("Waiting for a Palm handheld: press the HotSync button on the cradle."))


async def command_palm_info(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        system = await client.read_sys_info()
        user = await client.read_user_info()
        databases = await client.read_database_list(ram=True, rom=arguments.rom)
        await client.end_of_sync()
    print(_("Palm OS {version}, desktop link protocol {major}.{minor}").format(
        version=system.os_version, major=system.dlp_version[0], minor=system.dlp_version[1]))
    print(_("User: {user}").format(user=describe_user(user)))
    print(_("{count} databases:").format(count=len(databases)))
    for database in sorted(databases, key=lambda database: database.name.lower()):
        print(describe_database(database))


async def command_palm_backup(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        result = await backup_handheld(client, arguments.folder, everything=arguments.all,
                                       progress=lambda name: print(_("  reading {name}").format(name=name)))
        await client.end_of_sync()
    for name, count in result.written:
        print(_("backed up {name} ({count} entries)").format(name=name, count=count))
    for name, reason in result.failed:
        print(_("could not back up {name}: {reason}").format(name=name, reason=reason))
    print(_("{written} written, {unchanged} unchanged, {skipped} not backed up").format(
        written=len(result.written), unchanged=len(result.unchanged), skipped=len(result.skipped)))


def pc_identifier():
    settings = Settings.load()
    if not settings.palm_pc_id:
        settings.palm_pc_id = new_identifier()
        settings.save()
    return settings.palm_pc_id


async def command_palm_install(arguments):
    try:
        databases = load_installables(arguments.files)
    except InstallError as error:
        raise ValueError(str(error)) from error
    waiting()
    if arguments.card:
        async with palm_usb_session(arguments.wait) as client:
            volume = await choose_volume(client, arguments.volume)
            installed = await install_to_card(client, volume, arguments.files)
            await client.end_of_sync()
        for path in installed:
            print(_("copied to the card as {path}").format(path=path))
        return
    async with palm_usb_session(arguments.wait) as client:
        result = await install_files(client, databases, progress=lambda name: print(_("  installing {name}").format(name=name)))
        if result.reset_needed:
            await client.reset_system()
        await client.end_of_sync()
    for name in result.installed:
        print((_("replaced {name}") if name in result.replaced else _("installed {name}")).format(name=name))
    if result.reset_needed:
        print(_("The handheld will restart to finish installing."))


async def command_palm_user(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        user_id = await set_user(client, arguments.name, pc_identifier())
        await client.end_of_sync()
    print(_("HotSync user set to {name} (ID {user_id:#x})").format(name=arguments.name, user_id=user_id))


async def command_palm_sync(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        user = await client.read_user_info()
        if not user.name:
            await client.end_of_sync()
            raise ValueError(_("this handheld has no HotSync user yet; set one with 'classicsync palm user NAME'"))
        if not user.synced:
            await set_user(client, user.name, pc_identifier())
            user = await client.read_user_info()
        partnership = find_palm_partnership(user) or create_palm_partnership(user.name, user.user_id)
        options = partnership.load_options()
        if arguments.provider:
            options.provider = arguments.provider
        if arguments.only:
            options.object_types = arguments.only
        if arguments.folder:
            options.provider_settings["folder"] = arguments.folder
        if arguments.save:
            partnership.save_options(options)
        options.dry_run = arguments.dry_run
        found = []

        def duplicates(groups):
            extras = [item_id for group in groups.groups for item_id, _description in group.extras]
            if arguments.remove_duplicates:
                return extras
            found.extend(extras)
            return []

        report = await synchronize_handheld(client, partnership, pc_identifier(), options, print_progress,
                                            first_sync=lambda question: arguments.first_sync, log=print, duplicates=duplicates,
                                            find_duplicates=arguments.remove_duplicates)
        await client.end_of_sync()
    for action in report.actions:
        if action.action != "match" or arguments.verbose:
            print(_("would {action}").format(action=action) if report.dry_run else str(action))
    for error in report.errors:
        print(_("skipped {error}").format(error=error))
    summary = _("{device}: {summary} (dry run)") if report.dry_run else _("{device}: {summary}")
    print(summary.format(device=report.device, summary=report.summary()))
    if found:
        print(ngettext("{count} duplicate item found; run again with --remove-duplicates to remove it",
                       "{count} duplicate items found; run again with --remove-duplicates to remove them", len(found)).format(
            count=len(found)))


async def command_palm_plucker(arguments):
    compression = COMPRESSION_DOC if arguments.uncompressed else COMPRESSION_ZLIB
    document, skipped = build_plucker(arguments.sources, arguments.title, arguments.depth, compression,
                                      progress=lambda source: print(_("  reading {source}").format(source=source)))
    for source, reason in skipped:
        print(_("skipped {source}: {reason}").format(source=source, reason=reason))
    output = arguments.output or f"{document.name}.pdb"
    with open(output, "wb") as file:
        file.write(write_pdb(document))
    print(_("{name}: {pages} pages written to {output}").format(name=document.name, pages=len(document.records) - 1, output=output))
    if arguments.install:
        waiting()
        async with palm_usb_session(arguments.wait) as client:
            await install_files(client, [(output, document)])
            await client.end_of_sync()
        print(_("installed {name}").format(name=document.name))


def describe_card_file(item):
    if item.is_directory:
        return f"  {'<DIR>':>12}  {'':16}  {item.name}/"
    modified = item.modified.strftime("%Y-%m-%d %H:%M") if item.modified else ""
    return f"  {item.size:>12,}  {modified:16}  {item.name}"


async def command_palm_card_volumes(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        volumes = await card_volumes(client)
        await client.end_of_sync()
    if not volumes:
        print(_("No expansion card in the handheld."))
    for number, volume in enumerate(volumes, 1):
        print(f"{number}. {volume.describe()}")


async def command_palm_card_ls(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        volume = await choose_volume(client, arguments.volume)
        items = await list_directory(client, volume, arguments.path)
        await client.end_of_sync()
    print(card_path(arguments.path))
    for item in items:
        print(describe_card_file(item))


async def command_palm_card_find(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        volume = await choose_volume(client, arguments.volume)
        found = await find_files(client, volume, arguments.pattern, arguments.path)
        await client.end_of_sync()
    for item in found:
        print(item.path + ("/" if item.is_directory else ""))
    print(_("{count} found").format(count=len(found)))


async def command_palm_card_get(arguments):
    local = Path(arguments.local or posixpath.basename(card_path(arguments.remote)))
    if local.is_dir():
        local = local / posixpath.basename(card_path(arguments.remote))
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        volume = await choose_volume(client, arguments.volume)
        data = await read_file(client, volume, arguments.remote)
        await client.end_of_sync()
    local.write_bytes(data)
    print(_("{remote} -> {local} ({size:,} bytes)").format(remote=card_path(arguments.remote), local=local, size=len(data)))


async def command_palm_card_put(arguments):
    files = [Path(path) for path in arguments.files]
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        volume = await choose_volume(client, arguments.volume)
        for path in files:
            remote = await write_file(client, volume, posixpath.join(card_path(arguments.to), path.name), path.read_bytes())
            print(_("{local} -> {remote}").format(local=path, remote=remote))
        await client.end_of_sync()


async def command_palm_card_mkdir(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        volume = await choose_volume(client, arguments.volume)
        await client.create_directory(volume.ref, card_path(arguments.path))
        await client.end_of_sync()


async def command_palm_card_rm(arguments):
    waiting()
    async with palm_usb_session(arguments.wait) as client:
        volume = await choose_volume(client, arguments.volume)
        await delete_path(client, volume, arguments.path)
        await client.end_of_sync()


def add_card_commands(palm_commands):
    card = palm_commands.add_parser("card", help=_("browse and copy files on the handheld's expansion card"))
    card_commands = card.add_subparsers(dest="card_command", required=True)

    def card_command(name, handler, help_text):
        command = card_commands.add_parser(name, help=help_text)
        command.add_argument("--volume", type=int, default=1, help=_("card volume number, from 'palm card volumes' (default 1)"))
        command.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
        command.set_defaults(handler=handler)
        return command

    card_command("volumes", command_palm_card_volumes, _("list the card volumes and their free space"))
    card_command("ls", command_palm_card_ls, _("list a folder on the card")).add_argument("path", nargs="?", default="/")
    find = card_command("find", command_palm_card_find, _("search the card for names containing TEXT, or matching a pattern like *.pdb"))
    find.add_argument("pattern", metavar="TEXT")
    find.add_argument("path", nargs="?", default="/", help=_("folder to search (default: the whole card)"))
    get = card_command("get", command_palm_card_get, _("copy a file from the card"))
    get.add_argument("remote")
    get.add_argument("local", nargs="?")
    put = card_command("put", command_palm_card_put, _("copy files to the card"))
    put.add_argument("files", nargs="+")
    put.add_argument("--to", default="/", help=_("card folder to copy into, created if needed (default /)"))
    card_command("mkdir", command_palm_card_mkdir, _("make a folder on the card")).add_argument("path")
    card_command("rm", command_palm_card_rm, _("delete a file or empty folder on the card")).add_argument("path")


async def command_palm_ereader(arguments):
    book, warnings = build_ereader(arguments.source, arguments.title, arguments.author)
    for warning in warnings:
        print("  " + _("not kept: {warning}").format(warning=warning), file=sys.stderr)
    document = build_ebook(book)
    output = arguments.output or f"{document.name}.pdb"
    with open(output, "wb") as file:
        file.write(write_pdb(document))
    print(_("{name}: {chapters} chapters written to {output}").format(name=document.name, chapters=len(book.chapters), output=output))
    if arguments.install:
        waiting()
        async with palm_usb_session(arguments.wait) as client:
            await install_files(client, [(output, document)])
            await client.end_of_sync()
        print(_("installed {name}").format(name=document.name))


def add_commands(subparsers):
    palm = subparsers.add_parser("palm", help=_("talk to a Palm OS handheld over HotSync"))
    palm_commands = palm.add_subparsers(dest="palm_command", required=True)
    info = palm_commands.add_parser("info", help=_("show the handheld's OS, HotSync user and databases"))
    info.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
    info.add_argument("--rom", action="store_true", help=_("include databases in ROM"))
    info.set_defaults(handler=command_palm_info)
    backup = palm_commands.add_parser("backup", help=_("copy the handheld's databases to .pdb and .prc files"))
    backup.add_argument("folder")
    backup.add_argument("--all", action="store_true", help=_("include databases HotSync would leave out"))
    backup.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
    backup.set_defaults(handler=command_palm_backup)
    install = palm_commands.add_parser("install", help=_("install .prc, .pdb or .pqa files on the handheld"))
    install.add_argument("files", nargs="+")
    install.add_argument("--card", action="store_true", help=_("copy to the expansion card, into the folder the handheld uses for "
                                                              "that file type (usually /PALM/Launcher)"))
    install.add_argument("--volume", type=int, default=1, help=_("with --card: card volume number (default 1)"))
    install.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
    install.set_defaults(handler=command_palm_install)
    user = palm_commands.add_parser("user", help=_("set the handheld's HotSync user name"))
    user.add_argument("name")
    user.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
    user.set_defaults(handler=command_palm_user)
    sync = palm_commands.add_parser("sync", help=_("synchronize addresses, the date book, to do items and memos"))
    sync.add_argument("--dry-run", action="store_true", help=_("show what would change without changing anything"))
    sync.add_argument("--provider", help=_("sync provider (default: folder, or the saved one)"))
    sync.add_argument("--only", action="append", metavar="TYPE", choices=["contacts", "calendar", "tasks", "notes"],
                      help=_("only this type (repeatable)"))
    sync.add_argument("--folder", help=_("folder provider: where to keep the desktop copies"))
    sync.add_argument("--save", action="store_true", help=_("remember --provider, --only and --folder for this handheld"))
    sync.add_argument("--first-sync", choices=FIRST_SYNC_CHOICES, default=FIRST_SYNC_COMBINE,
                      help=_("what to do when both sides already have items"))
    sync.add_argument("--remove-duplicates", action="store_true",
                      help=_("look for items stored twice on this computer and remove the extra copies here and on the handheld"))
    sync.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
    sync.set_defaults(handler=command_palm_sync)
    plucker = palm_commands.add_parser("plucker", help=_("make a Plucker document from web pages or text files"))
    plucker.add_argument("sources", nargs="+", help=_("web addresses, HTML files or text files; the first is the home page"))
    plucker.add_argument("--title", help=_("document name (default: the first page's title)"))
    plucker.add_argument("--depth", type=int, default=0, help=_("follow links on the same site this many levels deep"))
    plucker.add_argument("-o", "--output", help=_("where to save the .pdb (default: the document name)"))
    plucker.add_argument("--uncompressed", action="store_true", help=_("don't compress, for viewers without SysZLib"))
    plucker.add_argument("--install", action="store_true", help=_("install it on the handheld afterwards"))
    plucker.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
    plucker.set_defaults(handler=command_palm_plucker)
    add_card_commands(palm_commands)
    ereader = palm_commands.add_parser("ereader", help=_("make a Palm Reader (eReader) book from an ebook or document"))
    ereader.add_argument("source", help=_("EPUB, PML, HTML, text, RTF, Word or OpenDocument file"))
    ereader.add_argument("--title", help=_("book title (default: from the book, or its file name)"))
    ereader.add_argument("--author", help=_("author (default: from the book)"))
    ereader.add_argument("-o", "--output", help=_("where to save the .pdb (default: the book title)"))
    ereader.add_argument("--install", action="store_true", help=_("install it on the handheld afterwards"))
    ereader.add_argument("--wait", type=float, default=DEFAULT_WAIT, help=_("seconds to wait for the handheld"))
    ereader.set_defaults(handler=command_palm_ereader)
