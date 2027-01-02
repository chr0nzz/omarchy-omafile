# Omafile helper protocol

`bin/omafile-helper` is a long-running Python 3 process. The shell plugin spawns one
instance and speaks newline-delimited JSON over stdin and stdout. Every line is a
complete JSON object. The helper never writes a partial line and never writes anything
to stdout that is not a response. Diagnostics go to stderr.

## Framing

A request is one JSON object per line:

```
{"id": 17, "op": "list", "path": "/etc", "hidden": false}
```

`id` is a positive integer chosen by the caller and unique among in-flight requests.
Every response echoes it. `op` names the operation. A cancellable request whose `id` is
already running is refused with `EBUSY`, and a request that cannot get a worker thread
fails with `EAGAIN`. Lines are read as raw bytes, so one bad line never stops the helper.

A response is one JSON object per line with `id` and `t` (type):

```
{"id": 17, "t": "entries", "c": [["hosts","f",221,1757400000,33188,null]]}
{"id": 17, "t": "done", "total": 184}
```

Response types: `entries`, `done`, `error`, `progress`, `conflict`, `changed`, `hit`,
`stat`, `du`, `space`, `drives`, `dirs`, `trash`, `thumb`, `thumbtypes`.

A streaming operation emits zero or more intermediate responses and exactly one
terminal response, which is either `done` or `error`. A non-streaming operation emits
exactly one `done` or `error`.

## Error shape

```
{"id": 17, "t": "error", "code": "EACCES", "message": "Permission denied", "path": "/root"}
```

`code` is the errno name where one applies, such as `ENOENT`, `EACCES`, `EINVAL`,
`ECANCELED`, `ETIMEDOUT`, `ESTALE`, `EBUSY`, `EAGAIN`, `E2BIG`, `EFBIG`, `ENOTDIR` or `EISDIR`.
The helper's own codes:

| Code | Meaning |
|---|---|
| `EUNSUPPORTED` | Unknown op, or a tool it needs is missing |
| `EINTERNAL` | Unexpected failure inside the helper |
| `EFAIL` | A tool failed; `message` has its output |
| `ECONFLICT` | `writetext`: the file changed or was deleted since it was read |
| `EBINARY` | `readtext`: not text the editor can keep exactly |
| `ELONGLINE` | `readtext`: a line over 20,000 characters |
| `EMOUNT` | udisks could not mount, unmount or power off |
| `ELOCK` | The drive was unmounted, but udisks could not lock it |
| `EUNLOCK` | udisks could not unlock the drive |
| `EPASSPHRASE` | Wrong passphrase |
| `EAUTH` | Authentication failed or was cancelled |
| `ELNKR` | `linkoder` failed |
| `E7ZIP` | `sevenzip` failed |

When the helper exits, the shell fails every request it had not answered yet with
`{"t": "error", "code": "EHELPER", "message": "The file helper stopped"}`.

## Entry encoding

Directory entries are positional arrays, not objects, because a large directory sends
hundreds of thousands of them and object keys dominate both transfer size and parse
time.

```
[name, kind, size, mtime, mode, linkTarget]
```

| Field | Type | Notes |
|---|---|---|
| `name` | string | basename only, never a path |
| `kind` | string | `d` directory, `f` regular file, `L` symlink to directory, `l` symlink to file, `b` broken symlink, `o` other (fifo, socket, device) |
| `size` | int | bytes, `0` for directories, target size for a symlink |
| `mtime` | int | unix seconds |
| `mode` | int | st_mode as an integer |
| `linkTarget` | string or null | only set when kind is `L`, `l` or `b` |

Names that are not valid UTF-8 are decoded with `surrogateescape` and re-encoded for
JSON with `\udcXX` escapes. The helper accepts the same encoding on input and restores
the original bytes before touching the filesystem. Qt's `JSON.stringify` writes a lone
surrogate raw, so the shell escapes them before sending a line; the helper also decodes
raw UTF-8 encoded surrogates with `surrogatepass`. A path is never passed through a
shell.

## Path safety

Every operation on a single item opens the parent folder one component at a time with
`O_PATH | O_NOFOLLOW` and then works relative to that handle. A symlinked folder on the
way is followed only when it is owned by the user or root and lives on a local
filesystem that is not a network or FUSE filesystem, not under `/mnt`, `/media` or
`/run/media`, and not in GVFS. Anything else fails with `ELOOP`. The last component must
be a plain name, never `.` or `..`.

## Operations

### list

```
{"id": N, "op": "list", "path": "/some/dir", "hidden": false, "chunk": 500}
```

Streams `{"t": "entries", "c": [...]}` in chunks of at most `chunk` entries, then
`{"t": "done", "total": <int>, "real": <path>}`. `real` is the folder's canonical path.
A folder with more than 200,000 entries stops there and adds `"truncated": true`.
Symlinks are not followed for the stat, and a symlink to anything other than a folder or
a regular file is reported as `o`. `hidden` defaults to `false` and controls dotfiles only.
Entries under the GVFS mount (`$XDG_RUNTIME_DIR/gvfs/…`, for example
`smb-share:server=…,share=…`) are listed from the directory entry alone: `size`
and `mtime` are `0` and the link target is `null`, because a per-entry stat would
cost a round trip per file on a network share. The shell stats items on demand.

### watch, unwatch

```
{"id": N, "op": "watch", "path": "/some/dir"}
{"id": N, "op": "unwatch", "target": W}
```

`watch` is a long-lived subscription that emits
`{"t": "changed", "path": "/some/dir", "names": ["a", "b"]}` whenever the directory
content changes. Events are coalesced over a 120ms window so a large extraction does
not flood the shell. `names` may be empty, meaning the caller should relist. Watching
uses inotify through ctypes and falls back to a 2 second scandir poll when inotify is
unavailable. On GVFS paths the poll compares names only (no per-entry stat), so a
file modified in place does not emit an event until it is renamed or replaced.
Each watch is its own subscription, so two watches on one folder are independent.
`unwatch` ends the watch whose id is `target` and replies `done` on the watch's own id,
or `EINVAL` on its own id when there is no such watch.

### stat

```
{"id": N, "op": "stat", "paths": ["/a", "/b"]}
```

Replies `{"t": "stat", "items": [{...}]}` then `done`. Each item carries `path`,
`name`, `kind`, `size`, `mtime`, `atime`, `ctime`, `mode`, `uid`, `gid`, `owner`,
`group`, `nlink`, `disk`, `inode`, `dev`, `mime`, `linkTarget`. A path that cannot be stat'd
yields an item with `error` set instead of the metadata fields.

```
{"id": N, "op": "stat", "paths": ["/a"], "pin": true}
```

With `pin: true` and a single path the item is opened through its parent folder handle with `O_PATH` and `O_NOFOLLOW`, and the handle is kept. The item then carries `pin`, a random token for `chmod` and `chown`. Properties asks this way, so the mode, owner and group it shows belong to the held item. At most 8 items are held and the oldest is dropped first. An item that cannot be opened this way is described from `lstat` without `pin`.

| Fields | Come from |
|---|---|
| `mode`, `uid`, `gid`, `owner`, `group`, `mtime`, `atime`, `ctime`, `nlink`, `disk`, `inode`, `dev` | The held handle |
| `kind`, `size` | The held handle. For a symlink, what the path leads to when it is read |
| `linkTarget` | The path, read with `readlink` |
| `name`, `mime` | The path |

### unpin

```
{"id": N, "op": "unpin", "pin": "token"}
```

Releases an item held by `stat`. Replies `done`, also for a token that is not held.

### guard

```
{"id": N, "op": "guard", "path": "/a/b"}
```

Replies `{"t": "guard", "folder": "/a"}` then `done`. The folders above `path` are opened one step at a time as under Path safety, following a trusted symlinked folder to where it leads, and each one gets the check the authenticated `chown` route makes: it belongs to root or you, and group and others cannot write to it unless it has the sticky bit. `folder` is the first one that fails, or `null`. A path that cannot be opened this way gets the error that route would give. Properties shows `folder` and offers no change that needs authentication while it is set.

### identity

```
{"id": N, "op": "identity"}
```

Replies `{"t": "identity", "uid", "user", "groups": [...], "root", "allUsers": [...], "allGroups": [...]}` then `done`. `groups` are the groups the caller belongs to. `allUsers` and `allGroups` list every account and every group on the machine, so the Properties Security tab can name every choice it has, including the ones the caller cannot set itself. When the helper runs as root, `users` lists every account and `groups` every group.

### opener

```
{"id": N, "op": "opener", "path": "/a"}
```

Replies `{"t": "opener", "mime", "handler"}` then `done`. `mime` is the type `gio info` reports, the same one `gio open` uses, and `handler` is the desktop file id `gio mime` reports as its default, or empty. `path` must be absolute.

### setopener

```
{"id": N, "op": "setopener", "mime": "text/plain", "handler": "app.desktop"}
```

Makes `handler` the default for `mime` through `gio mime`. `inode/directory` is refused, so Omafile's own folder handler is only changed by Default file manager.

### chmod

```
{"id": N, "op": "chmod", "path": "/a", "set": 420, "clear": 18, "recursive": false, "pin": "token", "restore": false}
```

Adds the `set` bits and removes the `clear` bits from the permission bits of the item `stat` held under `pin`, and of everything under it when `recursive`. Nothing changes unless every check passes:

| Check | Refused with |
|---|---|
| `pin` is given | `EINVAL` |
| The token is still held | `ESTALE` |
| The held item is not a symlink of any kind | `EINVAL` |
| The path, looked up again through its parent folder handle, still leads to the held item | `ESTALE` |
| The held item's permission bits are still the ones `stat` reported | `ESTALE` |

The item itself is changed through the held handle, never through the path. A tree is walked from the held folder: each folder is listed through a handle reopened from its own handle, and each item in it is opened by name from that listing handle with `O_NOFOLLOW` and changed through its own handle, so a file or folder put in its place cannot receive the change. Symlinks inside are skipped and never followed. Each folder, the held one included, gets the `set` bits before what is inside it is changed and loses the `clear` bits after, so taking away read or search permission does not stop the walk.

| Bits | Held item | Folders inside | Everything else inside |
|---|---|---|---|
| setuid in `set` | Added | Not added | Not added |
| setgid or sticky in `set` | Added | Added | Not added |
| Other `set` bits, every `clear` bit | Applied | Applied | Applied |

Replies `done` with `changed`, the number of items whose bits changed, `skipped`, the number of folders that could not be opened, and `skippedPaths`, the first 20 of them. What is inside a skipped folder is left as it was. An error part way through a tree also carries `changed`, the items already changed, and `failed`, the item it stopped at. Nothing is put back.

`restore: true` puts bits back on the held item after a later step failed. It skips the path and permission bits checks, since the held item is the one that was changed. It applies to the item itself only, so `recursive` with it is refused with `EINVAL`.

### chown

```
{"id": N, "op": "chown", "path": "/a", "owner": "name", "group": "name", "recursive": false, "privileged": false, "pin": "token"}
```

`owner` and `group` are optional but one is required. Names or numeric ids. `pin` is required, as for `chmod`: the path must still lead to the held item or the request is refused with `ESTALE`, and a held symlink of any kind is refused with `EINVAL`. The item itself is changed through the held handle, and a tree is walked from the held folder as for `chmod`. A symlink inside the tree has its own owner and group changed and is never followed. Replies `done` with `changed`, the number of items given the new ids, and `skipped` and `skippedPaths` as for `chmod`, or `EPERM` when the caller may not make the change. An error part way through a tree also carries `changed` and `failed`.

With `privileged: true` and the `pin` that `stat` gave for the item, the change is made through `/usr/bin/pkexec /usr/bin/chown -c --from=<uid>:<gid> <uid>[:<gid>] -- /proc/self/fd/0` instead, for a file or folder alike, so polkit asks for authentication the way mounting a drive does. A held symlink of any kind is refused with `EINVAL` before any prompt. Both programs are checked as root-owned non-symlinks in `/usr/bin`, `/bin` or `/usr/local/bin` first, and the numeric ids are resolved by the helper, so an unknown name fails with `EINVAL` before anything is asked.

The change is made on the held item, and its handle is the standard input of the elevated command. Before any prompt the path is looked up again through its parent folder handle, and the request is refused with `ESTALE` unless it still leads to the held item with the owner and group that were shown. The handle keeps the item alive, so a replacement cannot reuse its inode number. Without `pin` the request is refused with `EINVAL`, and with a token that is no longer held with `ESTALE`. `chown` acts on the handle and is never given the path, so swapping a folder in the path while the prompt is open cannot redirect the change. For a file or folder `chown` opens the handle, checks `--from` and makes the change through that one open item, so the check and the change cannot land on different items. The `--from` pair is the owner and group that were shown, so a change made while the prompt is open is left alone, and the helper reports it with `ESTALE` instead of success. `recursive` is refused with `EINVAL` before any prompt: `chown -R` checks each entry and then changes it by name, so an entry swapped in between would be changed unchecked. The route is refused with `EPERM`, before any prompt, when a folder in the path belongs to someone other than root or you, or is writable by group or others without the sticky bit, since that user could swap the item while the prompt is open. `guard` reports that folder ahead of time. A missing path gives `ENOENT` here as elsewhere.

Two minutes are allowed for the prompt. When they run out the helper stops the prompt's process group and reports `ETIMEDOUT`. If the kernel refuses that because the authentication went through and `chown` is already running as root, the helper waits for it and reports its real result instead. When the helper's standard input closes, or it gets `SIGTERM`, it does the same for every open prompt, starts no new one, and waits for each before exiting, so a stopped prompt is reported as `ECANCELED` and a change already running as root with its real result. If the helper is killed outright, `pkexec` is stopped by the kernel: it sets its own parent-death signal to `SIGTERM` before it asks polkit, and that setting is cleared only when it switches to root after the authentication, so a `chown` already running as root finishes. Errors: `EAUTH` when the authentication fails or is cancelled, `ETIMEDOUT` when the prompt goes unanswered, `ECANCELED` when Omafile closes during the prompt, `ESTALE` as above, `EUNSUPPORTED` when `pkexec` or `chown` is missing, and `EPERM` with the tool's message for anything else.

The request goes to polkit's `org.freedesktop.policykit.exec` action, whose policy is `auth_admin` with no `_keep`, so nothing is remembered once the dialog closes and the next change is asked for again. A cancelled prompt ends `pkexec` without running anything. An expired prompt, or one left open when the helper closes or is killed, is stopped as above, so no prompt is left waiting behind the window. The password is never held by omafile: keystrokes reach the session's polkit agent and PAM, and the helper only ever passes a handle and numeric ids.

When a change touches both the bits and the ownership the panel writes the bits first, since handing an item to another account can take this account's right to change the bits with it. If the ownership change is then refused or cancelled, the panel puts the bits back on a single item and says so. For a folder changed with everything inside it, the bits stay written and the message says that instead. A change that needs authentication covers the item alone, so the panel hides Apply to enclosed items while one is pending and says so.

| Panel | Behaviour |
|---|---|
| Confirming | The item, its token, the bits, owner, group, recursion and route are taken when Apply or Yes is pressed, and only those are sent |
| While a change runs | Every control on the Security tab is disabled, the dialog cannot be closed, replaced or switched to another item, and the token stays held |
| After a change | The panel stays busy until `stat` has described the item again with a new token, or that request fails. The old token is released when the new one arrives |
| A tree stopped part way | The message names the item and says how many items were already changed |
| Folders skipped | The message gives their number and the first one |
| Links | A symlink of any kind, found from the mode bits, gets no permission, owner or group change, and Inherit from refuses one as its source |
| Late replies | Details, `guard` replies and Inherit from reads for an item no longer shown, or older than the newest request, are dropped, and a token they hold is released |

### du

```
{"id": N, "op": "du", "path": "/some/dir"}
```

Streams `{"t": "du", "bytes": B, "files": F, "dirs": D, "partial": true}` at most four
times per second, then a final response with `"partial": false`, then `done`. Stays on
the starting filesystem, counts each folder once, and stops 256 levels deep. Cancellable;
the shell cancels it when Properties closes.

### copy, move

```
{"id": N, "op": "copy", "sources": ["/a/x"], "dest": "/b", "conflict": "ask"}
```

`conflict` is `ask`, `overwrite`, `skip` or `rename`. `overwrite` replaces clashing files
and merges clashing folders without asking. Streams
`{"t": "progress", "bytes": B, "total": T, "files": F, "filesTotal": FT, "current": "/a/x", "rate": R}`
at most ten times per second.

With `conflict: "ask"`, on a collision the helper emits
`{"t": "conflict", "source": "/a/x", "dest": "/b/x", "destKind": "f", "destSize": S, "destMtime": M, "seq": Q, "folders": false}`
and pauses that job until the caller sends:

```
{"id": N, "op": "resolve", "action": "overwrite", "applyAll": false, "seq": Q}
```

`action` is `overwrite`, `skip`, `rename`, `merge` or `cancel`; anything else is treated
as `cancel`. The first time a folder meets a folder of the same name in a job, the
conflict has `"folders": true` and asks how every folder in the job is handled: `merge`
merges them from then on, `overwrite` goes on to an ordinary conflict for each one, and
any other answer cancels the job. `applyAll` is ignored on this question. `applyAll` of
`overwrite` given on a conflict whose destination is a file never replaces a folder: each
folder is still asked about. Given on a conflict whose destination is a folder, it covers
later folders too. After every answer the destination is looked up again, and the
conflict is asked again when its device, inode or type changed. A `resolve` without the
matching `seq`, or a second answer to the same conflict, is ignored. Terminal response is
`{"t": "done", "copied": C, "skipped": S, "errors": [{"path": P, "message": M}], "kept": [{"path": P, "message": M}], "created": [{"source": S, "path": P}]}`.
`created` lists each top-level item the job actually placed and where, after any
renaming. Merged folders, skipped items and items with errors or kept parts are left
out, so undo can act on exactly what the job made. `kept` lists, at most 50, source
items a `move` copied but left in place: a file that changed during the move, a folder
that still holds something, or another filesystem mounted inside. A cancelled job ends
with `{"t": "error", "code": "ECANCELED"}` carrying the same `copied`, `skipped`, `errors`,
`kept` and `created` for what it did before the cancel.

Overwriting a file writes a `.omafile-part-*` temporary file next to it and renames it
over the old one only when the copy is complete. Without overwrite, names are placed
with `renameat2(RENAME_NOREPLACE)`, so an existing file is never replaced. The
destination folder is opened safely and checked to be the folder that was looked at,
and a source whose name is `.` or `..` is refused. A folder that appears at the
destination after the check, outside a merge, is a conflict like any other. Merging
never changes the mode or times of a folder that already existed. Replacing a folder
removes it as `delete` does, and stops when something in it cannot be removed.

Copying sets the mode and times of what it makes. For a source you do not own, setuid
and setgid are cleared and the umask applies. Data goes through `os.copy_file_range`
with an `os.read` and `write_all` fallback.

`move` renames within a filesystem. Across filesystems it copies each item, using the
`conflict` answer already given for it, then removes each copied file at its leaf after
checking its device, inode, size and modification time against the file it copied, and
removes each folder with `rmdir` only when it is empty. It never enters another
filesystem mounted inside a folder. Whatever stays is listed in `kept`.

A source that is the destination itself, such as a paste back into the same folder,
never goes through `conflict`: `copy` writes a renamed copy beside it and `move` skips it.
A folder is refused as a source when the destination is that folder or inside it, and a
folder is never replaced when it holds the item being copied or moved over it. Both are
reported in `errors`.

### clipset, clipget, clipclear

```
{"id": N, "op": "clipset", "mode": "copy", "paths": ["/a/x"]}
{"id": N, "op": "clipget"}
{"id": N, "op": "clipclear"}
```

The system clipboard, through `wl-copy` and `wl-paste`. `clipset` with `mode: "copy"`
offers `text/uri-list`; `mode: "cut"` offers `x-special/gnome-copied-files`, which GNOME
Files reads as a move. `clipget` replies `done` with `mode` (`copy` or `cut`) and `paths`,
read from either type, and an empty `paths` when the clipboard holds no files.
The `image` field names an available image MIME type when there are no files, or is empty.
`clipclear` always replies `done`. A missing `wl-copy` or `wl-paste` is `EUNSUPPORTED`.
Every read has a 3 second limit. A file list over 1 MB or 20,000 paths fails with `E2BIG`.

### cliptext

```
{"id": N, "op": "cliptext"}
```

Replies `done` with `text`, the clipboard's plain text, for pasting into a text field.
At most 64 KB, or `limit` bytes up to 1 MB when given, which the text editor uses; more
fails with `E2BIG`. Text fields never read the clipboard through
Qt, so this is the only path clipboard text takes into the shell.

### linkoder

```json
{"id":1,"op":"linkoder","path":"/home/me/notes.md","mode":"rich","variant":"v3","fragment":false,"memoryMB":1024}
```

Encode one regular file with `rich`, `safe` or `make`. `variant` accepts `v1` through `v4`. Optional `linkBase` and `makeBase` override the viewers. Optional `memoryMB` is the worker's memory budget in megabytes and must be one of the budget slider's stops: 1024, 1536, 2048, 3072 or 4096. Anything else, a missing field or a value between two stops included, is the 1024 MB default, since a runtime started under a boundary between two stops can crash before it reads a byte. A file over 16,000,000 bytes is refused before a worker starts. At most two encodes run at once, and their budgets add up to at most 4096 MB; one that does not fit waits up to 15 seconds, then fails. On success, `done` contains `url` to open, `copied: "fragment"` for a Shift action, or `copied: "url"` when the full URL exceeds 120,000 bytes. Clipboard writes use stdin. A fragment over 1,000,000 bytes after the encoder's fallback is an error. Supports `cancel`; failures return `ELNKR`, `EINVAL` or `ECANCELED`.

### readtext, writetext

```
{"id": N, "op": "readtext", "path": "/home/me/.bashrc"}
{"id": N, "op": "writetext", "path": P, "text": T, "expect": {"ino", "dev", "mtimeNs", "size"}, "force": false, "crlf": false, "bom": false}
```

`readtext` follows links to the real file, opens it with `O_NOFOLLOW` through a safe parent
handle, and replies `{"t": "text", "text", "path", "crlf", "bom", "writable", "ino", "dev",
"mtimeNs", "size"}` then `done`. `path` is the real file. Windows line endings become `\n`, with
`crlf` true when most lines had them, and a UTF-8 byte order mark is removed and reported in `bom`.
`ino`, `dev` and `mtimeNs` are strings. Errors: `EINVAL` for anything but a regular file,
`EFBIG` over 1 MB, `ELONGLINE` for a line over 20,000 characters, and `EBINARY` for a file with a NUL
byte, that is not UTF-8, or that has a carriage return outside a Windows line ending.

`writetext` saves `text` as UTF-8 to `path`, turning `\n` back into `\r\n` when `crlf` is set and
adding the byte order mark when `bom` is set. Unless `force` is set, the file must still be the
one `expect` describes, or it fails with `ECONFLICT` and `message` `changed` or `deleted`. A file
you own with one link is replaced: the text goes to a new temporary file in the same folder with
the old permissions and group, is synced, and is renamed over the old one. A file with more links,
one you do not own, or one whose folder refuses the temporary file is overwritten in place,
after its new length is reserved with `posix_fallocate`, so running out of space leaves the
old contents. A link or anything else that is not a regular file is
refused with `EINVAL`, even with `force`. Replies `done` with the new `ino`, `dev`, `mtimeNs` and
`size`. Text over 8 MB, or text that cannot be UTF-8, fails with `EFBIG` or `EINVAL`.

### duplicates

```
{"id": N, "op": "duplicates", "root": "/home/me", "path": "/home/me/photo.jpg", "hidden": false}
```

Cancellable. Walks `root` without following links or leaving its drive, skipping the trash, and
hidden files and folders unless `hidden` is set. With `path`, it finds copies of that file;
without it, every group of identical files. Files are compared by size, then by a BLAKE2 hash of
their first and last 64 KB, then by a hash of every byte, each read with `O_NOFOLLOW`. Empty files
never match, and hard links to one file count once. Emits `{"t": "progress", "phase", "files",
"current", "done", "total"}` with `phase` `looking` or `comparing` about three times a second.
Replies `done` with `groups`, each `{"size", "items": [{"path", "mtime", "size"}]}`, the picked
file first or else oldest first, groups with the most space to free first, plus `scanned` and
`truncated`, which is set after 300,000 candidate files or 2,000 groups. Errors: `EINVAL`, for
example for an empty `path`, `ENOTDIR`, and `ECANCELED`.

### samedev

```
{"id": N, "op": "samedev", "path": "/a/x", "dest": "/b"}
```

Replies `done` with `same`, whether both are on one filesystem. A drop moves when they
are and copies when they are not.

### trash, delete, restore

```
{"id": N, "op": "trash", "paths": ["/a/x"]}
{"id": N, "op": "delete", "paths": ["/a/x"]}
{"id": N, "op": "restore", "items": [{"name": "x", "files": "/home/me/.local/share/Trash/files", "dev": "2049", "ino": "1234"}]}
```

`trash`, `delete` and `restore` open folders as described in Path safety.
`trash` implements the freedesktop trash specification directly: `$XDG_DATA_HOME/Trash`
with `files/` and `info/`, a `DeletionDate` in local time, `%`-encoded paths in
`Path=`, and de-duplicated names. Files on another filesystem go to that volume's
`.Trash-$uid/`. Moving to a trash on another filesystem uses the same copy as `move`. If
part of the item stays behind, the result is not `ok`, and the part that moved stays in
the trash with its `.trashinfo`. `delete` is permanent, and the plugin asks first unless
`confirmDelete` is off. It removes folders through open folder handles and never enters
another filesystem mounted inside. A result that is not `ok` carries `left`, at most 50
`{"path", "message"}` entries for what stayed. Deleting an item that sits directly in a
trash `files/` directory also removes its `.trashinfo` once the item is gone, so the trash
count stays right. Both reply `{"t": "done", "results": [{"path": P, "ok": true}]}`. A
successful `trash` result also carries `trashinfo`, the name of the `.trashinfo` entry it
created, and `trash`, the trash folder it went to as `{"files", "dev", "ino"}`, with `dev`
and `ino` as strings.

Each `restore` item names the entry, with or without `.trashinfo`, and the trash folder
it is in by the `dev` and `ino` of its `files` folder, as `trash` or `trashinfo` reported
them. `files` is informational. An item without them is refused, and an item is only
restored from the trash folder whose `files` folder has that device and inode, or fails
with `that trash folder is not available`. `restore` never replaces a file that is back
at the original path (`EEXIST`), recreates missing parent folders safely, and refuses a
`Path=` with `..`, or one outside the drive for a drive's trash, as `invalid trashinfo`. A
restore to another filesystem that leaves part behind keeps the `.trashinfo`. Results
carry the restored path.

### trashinfo, emptytrash

```
{"id": N, "op": "trashinfo"}
{"id": N, "op": "emptytrash"}
```

`trashinfo` replies `{"t": "trash", "count": C, "bytes": B, "infoDirs": [...], "roots": [...]}`,
where `roots` lists each trash folder as `{"files", "dev", "ino"}` for `restore`. With
`"items": true` it also sends `items`, at most 5,000, where each item is
`{"name", "original", "deleted", "size", "kind"}`; the shell does not ask for them. The count comes from
the `.trashinfo` entries, not the files, so `infoDirs` lists the directories to `watch` to
be told when the trash changes. There is one per trash root, so a removable drive with its
own trash adds an entry and the list changes when that drive is mounted or unmounted.
`emptytrash` removes every item in every trash folder it knows about through open folder
handles, never entering another filesystem mounted inside, and removes an item's
`.trashinfo` only once the item is gone. It replies `{"t": "done", "left": N, "failed":
[{"path", "message"}]}`, where `left` counts the items that stayed and `failed` names at
most 50 of them.

### baricon, barsettings

```
{"id": N, "op": "baricon", "action": "status" | "add" | "remove"}
{"id": N, "op": "barsettings", "settings": {"showHidden": true}}
```

Both edit `~/.config/omarchy/shell.json`, which the shell reloads on its own.

`baricon` replies `{"t": "baricon", "present": P, "trashIcon": T, "count": C}`, plus
`"changed"` for `add` and `remove`. `add` inserts `{"id": "xyzlab.omafile", "mode":
"trash", "trashConfirm": true}` directly after the existing Omafile entry, or at the end
of the last bar section when there is none. `remove` deletes every Omafile entry whose
mode is `trash`. Both are idempotent.

`barsettings` merges `settings` into the Omafile bar entries and replies
`{"t": "barsettings", "changed": B}`. It never writes `id` or `mode`, so a trash entry
cannot be turned back into a file manager entry by a settings change. Entries in trash
mode only accept the keys in `TRASH_ENTRY_KEYS`, currently `trashConfirm`; everything else
lands on the file manager entry alone. This exists because the shell's own
`updateEntryInline` rewrites every entry sharing a plugin id with the same object, which
erases the trash entry's mode.

Writes go to a temporary file in the same directory and are renamed into place, so a
partial write cannot leave the shell without a config.

### mkdir, mkfile, rename, symlink

```
{"id": N, "op": "mkdir", "path": "/a/new"}
{"id": N, "op": "mkfile", "path": "/a/new.txt"}
{"id": N, "op": "rename", "path": "/a/old", "newName": "new"}
{"id": N, "op": "symlink", "target": "/a/x", "path": "/b/x"}
```

Each opens the parent folder as described in Path safety and works relative to it, then
replies `done` with the resulting `path`, or `error`. `rename` refuses a `newName` that is
not a plain name (`EINVAL`) and never replaces an existing item (`EEXIST`).

### search

```
{"id": N, "op": "search", "root": "/home/u", "query": "report",
 "mode": "substring", "maxResults": 2000, "maxDepth": 12, "hidden": false}
```

`mode` is `substring`, `glob` or `regex`. Streams
`{"t": "hit", "path": P, "name": N, "dir": D, "kind": K, "size": S, "mtime": M}` and
ends with `{"t": "done", "truncated": bool, "scanned": int}`. Skips `.git`, and does not
cross filesystem boundaries or follow symlinked directories.

### peek

```
{"id": N, "op": "peek", "path": "/a/config.yml", "limit": 262144}
```

Replies `{"t": "peek", "text": S, "binary": B, "truncated": T, "size": N}` then `done`.
Reads at most `limit` bytes, capped at 256 KB, for the preview. A file with a NUL byte
in its first 8 KB, or one that is mostly not UTF-8, comes back with `binary: true` and
empty `text`. A directory fails with `EISDIR`, and anything that is not a regular file,
such as a pipe or a device, fails with `EINVAL` without being read.

### thumb

```
{"id": N, "op": "thumb", "path": "/home/me/Videos/clip.mp4", "size": "large"}
```

Replies `{"t": "thumb", "thumb": "/home/me/.cache/thumbnails/large/<md5>.png"}` then
`done`. Cancellable. `size` is one of `large` (256 px, the default), `x-large` (512),
`xx-large` (1024), `preview-2048`, `preview-4096` or `preview-7680`. The `preview-` sizes are not part
of the standard: they are made by the same thumbnailer with up to 90 seconds instead of 20,
checked the same way with their own size limit, and kept in
`$XDG_CACHE_HOME/omafile/previews/<size>`. That cache keeps the newest 2 GB or 500 files across all
sizes, a hit counts as new, and it is never thumbnailed itself. Thumbnails are read and copied a
chunk at a time, so the helper never holds a whole large preview in memory. The cache follows the freedesktop Thumbnail Managing Standard, so
thumbnails made by GNOME Files and other file managers are reused and theirs reuse ours.
A cached thumbnail counts only when its `Thumb::URI` and `Thumb::MTime` match the file,
it is no larger than 1024 px on either side, and it holds nothing but pixel chunks
(`IHDR`, `PLTE`, `tRNS`, `IDAT`, `IEND`, `gAMA`, `sRGB`, `cHRM`, `sBIT`) plus at most 16 KB of
`tEXt`; the requested size and every larger one are tried. Thumbnails the helper writes
keep only those pixel chunks from the thumbnailer's output and add the `Thumb::` fields, so
the shell never decodes metadata from a file it was shown. The shell shows images, including
the full preview, only through this operation.

On a miss the helper runs the system thumbnailer registered for the file's MIME type in a
`*.thumbnailer` file in `/usr/local/share/thumbnailers` or `/usr/share/thumbnailers`, owned by
root and not writable by others, such as
ffmpegthumbnailer for video or evince-thumbnailer for PDF. At most two run at once, each
at a lower priority and for at most 20 seconds, never through a shell. A thumbnailer
that fails leaves a marker in `fail/omafile-<version>/`, and a failure recorded there by
any app is not retried until the file changes. Files without a thumbnailer, earlier
failures and files inside the thumbnail cache fail with `EUNSUPPORTED`. A relative path
fails with `EINVAL`.

### audiopreview

```
{"id": N, "op": "audiopreview", "path": "/home/me/Music/song.mp3"}
```

Cancellable. Makes a copy of the first audio stream for the shell to play, so the shell's
media player never parses the original file. Runs `ffprobe` for the `title`, `artist`,
`album_artist` and `album` tags, each cut to 256 characters, and `ffmpeg -map 0:a:0 -c copy
-map_metadata -1 -map_chapters -1` into a Matroska file in `$XDG_CACHE_HOME/omafile/preview`,
mode 0600, with the source passed as an open handle. Cover art, other streams, chapters and
tags are dropped. Replies `done` with `path`, `title`, `artist` and `album`. Only the two most
recent copies are kept. Errors: `EINVAL` for anything that is not a regular file, `EFBIG` over
1 GB, `EUNSUPPORTED` without ffmpeg, `ETIMEDOUT` after 90 seconds, `ECANCELED`, and `EFAIL`.

### thumbtypes

```
{"id": N, "op": "thumbtypes"}
```

Replies `{"t": "thumbtypes", "exts": ["avi", "mkv", "mp4", "pdf", ...]}` then `done`:
the lowercase file extensions some installed thumbnailer can handle.

### defaults

```
{"id": N, "op": "defaults", "names": ["code", "nvim", "~/.local/bin/omp"]}
```

Replies `{"t": "defaults", "editor": E, "agent": A, "agentFound": B, "found": {name: B}}` then `done`.
`editor` is Omarchy's default editor from `~/.local/state/omarchy/defaults/editor`, or `nvim`
like `omarchy default editor`. `agent` is Omarchy's default agent from
`~/.config/omarchy/defaults/agent`, or empty. Either is used only when its first line is a plain
program name. `found` says, for each of up to 64 `names`, whether that program exists: a plain
name is looked up on the helper's `PATH`, an absolute or `~/` path must be an executable regular
file, and anything else is not found. Nothing is run. Errors: `EINVAL` for a bad `names`.

### recent, forgetrecent

`recent` lists local files and folders from XDG's `recently-used.xbel`. Send `{"id":1,"op":"forgetrecent","paths":["/home/me/notes"]}` to forget exact paths, or `{"id":1,"op":"forgetrecent","all":true}` for all local entries, including those outside the displayed list. Neither request changes the files or non-local history. The reply includes the number of bookmarks removed.

### bookmarks, setbookmarks

```
{"id": N, "op": "bookmarks"}
{"id": N, "op": "setbookmarks", "items": [{"path": "/home/me/Projects", "label": "Work"}]}
```

`bookmarks` replies `{"t": "bookmarks", "items": [{"path": P, "label": L}], "file": F, "dir": D}`
then `done`, reading the GTK bookmarks file `$XDG_CONFIG_HOME/gtk-3.0/bookmarks` that GNOME Files
and the file chooser share. Only local `file://` entries are returned. `setbookmarks` rewrites the
file atomically with the given folders in order, and keeps every line it does not manage, such as
`sftp://` bookmarks, after them.

### counts

```
{"id": N, "op": "counts", "paths": ["/home/me/Music", "/home/me/Videos"], "hidden": false}
```

Cancellable. Replies `{"t": "counts", "counts": {"/home/me/Music": 12, ...}, "limit": 100000}` then
`done`: how many entries each folder holds, for grid captions. Dotfiles count only when `hidden`
is true, a folder that cannot be read counts as `-1`, and counting stops at `limit`. At most 500
paths are counted per request.

### freespace

```
{"id": N, "op": "freespace", "path": "/home"}
```

Replies `{"t": "space", "total": T, "free": F, "used": U, "mount": M}` then `done`.

### drives

```
{"id": N, "op": "drives"}
```

Replies `{"t": "drives", "drives": [{"name", "path", "label", "size", "fstype", "mount", "removable", "free", "total", "mountable", "locked"}]}`
then `done`. Sourced from `lsblk -J -b -o ...` and `findmnt -J -b`. Both tools are part
of util-linux and are always present. A missing tool yields an empty list, never an
error. `mountable` is true for an unmounted partition with a filesystem udisks can mount.
Swap, LUKS, LVM and RAID members, and EFI, BIOS boot, Microsoft reserved and Windows
recovery partitions are never mountable. `locked` is true for a LUKS container that is
not unlocked, one with no device inside it. Unlock it with `unlockdev`. The filesystem
inside an unlocked container takes `removable` from the container. Free space is read for every mount at once with
a 1.5 second limit; a mount that does not answer is left without `free` and `total`, and
keeps at most one waiting thread no matter how often drives are polled.

### mountdev, unmountdev

```
{"id": N, "op": "mountdev", "device": "/dev/sdb1"}
{"id": N, "op": "unmountdev", "device": "/dev/sdb1", "powerOff": false}
```

Runs `udisksctl mount -b` or `udisksctl unmount -b`. `device` must be a path under `/dev/`.
`mountdev` replies `done` with `path`, the new mount point. When the unmounted device is
the filesystem inside a LUKS container, `unmountdev` then locks the container with
`udisksctl lock -b`. With `powerOff: true` it then runs `udisksctl power-off -b` on the
container, or on the device itself. It replies `done` with `locked`. Errors: `EINVAL` for
a bad device, `EUNSUPPORTED` without udisksctl, `ETIMEDOUT`, `EMOUNT` with udisks'
message, and `ELOCK` when the unmount worked but the lock did not.

When `udisksctl` does not answer in time, the helper stops it and checks the drive with
`lsblk` for up to 30 seconds, since udisks finishes the change on its own. If the change
happened, the helper carries on: an unmount goes on to the lock and the power off, an
unlock goes on to the mount, and the reply is the real result. `ETIMEDOUT` means the
change had not happened when the helper stopped checking. It may still happen, so check
the drive again. `message` says which step was still running.

### unlockdev

```
{"id": N, "op": "unlockdev", "device": "/dev/sda3", "passphrase": "..."}
```

Runs `udisksctl unlock -b <device> --key-file /dev/stdin` with the passphrase on standard
input, never in argv, then mounts the unlocked device as `mountdev` does. A container
that is already unlocked is mounted as it is. Replies `done` with `device`, the unlocked
device, and `path`, the mount point. When the mount fails, `path` is empty and `message`
says why. The container stays unlocked. Errors: `EINVAL` for a bad device or an empty
passphrase, `EPASSPHRASE` for a wrong passphrase, `EUNLOCK` with udisks' message,
`EUNSUPPORTED` without udisksctl, and `ETIMEDOUT` after two minutes, which leaves time
for a polkit prompt, checked as for `unmountdev`.

### extract

```
{"id": N, "op": "extract", "path": "/home/me/Downloads/photos.zip"}
```

Cancellable. Opens the archive and a new private temporary folder next to it as handles,
runs `bsdtar -xvf - -C /proc/self/fd/<folder>` with the archive on standard input, then
moves the result into place without replacing anything. While it runs it emits
`{"t": "progress", "bytes", "total", "files", "filesTotal": 0, "current", "rate"}` about four
times a second: `bytes` is how far bsdtar has read into the archive, from its file position in
`/proc/<pid>/fdinfo`, `total` is the archive size, and `files` counts entries extracted so far. A single
top-level item lands next to the archive as is; several go into a new folder named after
the archive without its suffix. Clashing names get ` (1)`, ` (2)` and so on. Replies `done`
with `path`, the extracted item or folder. bsdtar keeps entries inside the folder: absolute
paths and `..` are refused. Errors: `EINVAL` when `path` is not a file, `EUNSUPPORTED`
without bsdtar, `ECANCELED`, and `EFAIL` with the tool's message. The temporary folder is
removed on failure, or by a later helper if this one was killed (see Concurrency).

### compress

```
{"id": N, "op": "compress", "paths": ["/home/me/photos", "/home/me/notes.txt"], "name": "Archive.zip"}
```

Cancellable. Every path must be absolute and in the same folder. `name` must end in `.zip`,
`.tar.xz`, `.tar.gz` or `.7z`, which picks the format, and must be a plain name. Runs
`bsdtar -cv --format <format> -f - -C /proc/self/fd/<folder> --null -T -`, with the folder
as an open handle, the archive written to a new temporary file on standard output, and
the item names on standard input,
NUL separated, so no name is ever read as an option. Symlinks are stored as links, never
followed. The finished archive is linked into place under `name`, or `name (1)`, `name (2)` and so
on, without replacing anything. Emits `progress` like `extract`, where `bytes` and
`total` count the regular file bytes added so far and in all. Replies `done` with `path`.
Errors: `EINVAL`, `ENOENT`, `EUNSUPPORTED` without bsdtar, `ECANCELED`, and `EFAIL` with the
tool's message. The temporary file is removed on failure.

### sevenzip

```json
{"id":1,"op":"sevenzip","action":"list","path":"/home/me/photos.zip","folder":"2026","query":"beach","page":0}
```

| Action | Request and reply |
| --- | --- |
| `probe`, `identify` | Check the installed `7zip` package and return writable `formats`, or recognize one regular file by content and return `readable`. |
| `list`, `release` | List a virtual folder or search member paths within it. Returns `rows` (up to 256), `total`, `page`, `pages`, `folder`, `kind`, `protected`, `multipart` and `identity`: the archive's `dev`, `ino`, `size` and `mtimeNs` as strings, those of the original archive for a `nested` handle. Release drops the cached listing for that path. Neither operation extracts members. |
| `create`, `add` | Give an absolute archive `path` and absolute `sources`. Create takes a writable `format` and optional `level`, `method`, `threads`, `dictionary`, `solid`, `password`, `hideNames` and `aes` (zip: AES-256 unless `false`, which gives ZipCrypto). Add needs the `identity` from the last `list`. With `format: "tar"`, set `compression` to a codec from the probe's `streams` to compress the TAR. Use the codec itself as `format` to compress one file. Add places sources under `folder`; conflicts use the normal `resolve` handshake. A source that is itself a link is stored as its target; a link or special file met inside a walked folder is never followed, is left out, is listed in an `archiveWarning` and is counted in `skipped`, as is an entry whose name 7-Zip cannot address (a control character, or a path longer than 4096 characters or 512 folders); naming such a source directly is still refused. |
| `extract`, `move` | Give an existing `dest`, optional `folder`, `password` and `threads` (0 = automatic, 1-256 = requested). Omit `members` to extract the folder contents, or pass full member names. For a whole compressed TAR, `tarMode: "file"` delivers the TAR itself; `"contents"` (the protocol default) unpacks its members. Set `extractHere` on whole-archive extraction for the file manager's grouped, uniquely named output. Each name in `members` is delivered as itself into `dest`, also when it sits below `folder`. Move needs the `identity` from the last `list` and removes only explicitly selected, delivered members. Links and special members cannot be extracted. |
| `openInside`, `closeInside` | Open a regular `member` and receive a `nested` handle and `writable` flag. The working copy goes in `$XDG_RUNTIME_DIR/omafile-archives`, which must be yours with mode 0700. The member is streamed through the helper, which stops it and removes the partial copy once it passes the size the archive lists for it, or the free space in that folder minus the larger of 64 MB and a tenth of it. A member listed larger than that is refused before anything is written. Keep the original archive `path` when passing that handle to list, extract, move, open another layer or close it. A successful nested move returns `rewritten: true`. |

Operations run off the shell thread and support `cancel`. A password is passed through standard input, never in an argument or setting. Updates use a private working archive and replace the original only on success, keeping its permission bits.

| Limit | Value |
| --- | --- |
| Members read by `list` and `add` | 100,000, counting inferred folders |
| Members read by `extract`, `move` and `openInside` | 250,000, counting inferred folders |
| Member name characters per listing | 67,108,864, counting inferred folders |
| `warnings` per reply | 50 lines and 16,384 characters, each line cut to 2,048, then `(+N more warnings)` |

An `archiveWarning` event includes the native or member diagnostic, cut to 2,048 characters, and a `seq`. Reply with `resolve` and `continue`, `continueAll` (this job only), or `cancel`. Member names 7-Zip cannot address and duplicate names each give one warning with the count and up to 8 names. While 7-Zip writes an archive, `create` and `add` stream `progress` events with `percent` from 0 to 100 and the `current` file it is reading. Completed operations can return `warnings`, `nothingExtracted`, or `sourceRetained` when a move delivered files but left the archive unchanged, with the reason in `warnings`.

A `cancel` that arrives once a `move` has finished delivering files, or after `create`, `add` or a move replaced the archive, does not undo it: the reply is `done` with what happened. A `cancel` during delivery stops the copy with `ECANCELED`; files already delivered stay and the archive is unchanged. Errors: `ESTALE` when `identity` is missing or no longer matches the archive, `ECANCELED`, and `E7ZIP` with 7-Zip's message.

### transcode

```
{"id": N, "op": "transcode", "paths": ["/home/me/Pictures/a.heic"], "format": "jpg", "resolution": "medium"}
```

Cancellable. Every path must be absolute. `format` is `jpg`, `png`, `webp`, `avif` or `jxl` for pictures and `mp4` or
`gif` for videos. `resolution` is `high`, `medium`, `low`, `original` or `lossless` for pictures and `4k`, `1080p`,
`720p` or `original` for videos. `original` does not resize, except that video sizes are rounded
down to even numbers. `lossless` is only for a JPEG made into `jxl`: it runs
`cjxl --lossless_jpeg=1` on the handles, which keeps the JPEG's metadata so `djxl` can rebuild it
byte for byte. Each file is opened as a handle and recognised by its first bytes;
anything that is not a PNG, JPEG, GIF, WebP, TIFF, BMP, HEIC, AVIF or JPEG XL picture or an MP4, MOV,
Matroska, AVI, MPEG or FLV video is refused without running a tool. Pictures go through
`magick` with the input format pinned (`PNG:/proc/self/fd/<n>[0]`), `-auto-orient`, `-strip` and
resource limits. Videos go through `ffmpeg -nostdin -protocol_whitelist file -format_whitelist
mov,matroska,avi,mpegts,flv,mpeg` with metadata and chapters removed. Output goes to a new
temporary file in the same folder, linked into place as `<name>-<resolution>.<format>`, or
`(1)`, `(2)` and so on, without replacing anything. Emits `{"t": "progress", "files",
"filesTotal", "current"}` before each file. Replies `done` with `outputs`, the files made, and
`failures`, `[{"path", "message"}]` for files that could not be. A file that fails does not
stop the rest. Errors: `EINVAL`, `ECANCELED`, and `EFAIL` when nothing could be made.

### dirs

```
{"id": N, "op": "dirs"}
```

Replies `{"t": "dirs", "dirs": {"desktop": P, "documents": P, "downloads": P, "music": P, "pictures": P, "videos": P, "templates": P, "publicshare": P}}`
then `done`. Parsed from `~/.config/user-dirs.dirs`, falling back to the XDG defaults.
A directory that does not exist is omitted.

### cancel

```
{"id": N, "op": "cancel", "target": M}
```

Cancels in-flight request `M`. The cancelled request terminates with
`{"t": "error", "code": "ECANCELED"}`, except a `sevenzip` change that has finished delivering
files or replaced the archive, which replies `done` with what it did. Replies `done` on its own id.

### ping

```
{"id": N, "op": "ping"}
```

Replies `{"t": "done", "version": "1.0.0", "pid": <int>, "inotify": true}`.

## Concurrency

The helper serves requests concurrently on worker threads. Listing, searching, du and
transfers each run on their own thread so a slow network mount never blocks the bar.
Writes to stdout are serialized behind a single lock so lines never interleave.

When standard input closes, or the helper gets `SIGTERM`, it stops reading requests,
stops any `pkexec` prompt as described under `chown`, cancels every running job, and
waits for every job to finish or cancel before it exits.

The shell stops the helper with `SIGKILL` when the plugin reloads, is turned off or is
updated, so nothing above runs then.

| On `SIGKILL` | What happens |
|---|---|
| Tools the helper started | Every one except `pkexec` gets a parent-death `SIGKILL`, so it stops with the helper. `pkexec` sets its own parent-death signal, as described under `chown` |
| Replies | Lost. The shell fails every unanswered request with `EHELPER` |
| Temporary files and folders | `.omafile-part-`, `.omafile-extract-`, `.omafile-compress-` and `.omafile-transcode-` names carry the helper's process id. The next helper removes those of a stopped helper, owned by you, the first time it writes into that folder. 7-Zip scratch folders are cleaned as described under the 7-Zip tools |

## Safety

The helper runs with the invoking user's permissions. Its one escalation is the owner or
group change described under `chown`, made with `pkexec chown` on a held item. It contains
no `sudo`, no shell invocation, no network access and no third-party imports. Every
subprocess it does spawn is a fixed argv list of a trusted system tool, such as util-linux, udisksctl or bsdtar, except the Linkoder runtime, which can come from your `PATH` as SECURITY.md describes.

### clipimage

```
{"id": N, "op": "clipimage", "dest": "/a", "type": "image/png"}
```

Saves clipboard image bytes under a unique `Pasted image` name in `dest`. `dest` is opened
as described in Path safety, and the file is created in it with `O_EXCL` and `O_NOFOLLOW`. Replies
`clipimage` with `path`, then `done`. Accepts PNG, JPEG, WebP, GIF and BMP MIME types.
