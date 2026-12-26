# Fork migration to Limusic 2.0

This branch is a work in progress. Keep the 1.6.0 installer and a backup of the classic profile available. Test with an isolated profile before opening your personal library.

## Engine and library

The existing SQLite download tables and managed audio directory remain in use. The core resumes the queue at startup, skips complete local files during stream resolution and keeps the managed directory out of the local music scan. A settings export carries the quality preference. The parent directory remains machine specific.

Before merging, test an isolated copy of a classic library with completed, paused and partial tracks, collections, missing files and a disconnected disk. Finish the native library, track and collection controls, progress events, folder selection and cleanup. Check offline playback after a restart. Confirm keyboard shortcuts and URL entry against [the classic behavior](OPEN-LINKS.md). The upstream title bar already accepts links and uses Ctrl+L for Like.

## Builds and updates

The synchronization workflow reads the package version from native/Cargo.toml. The release coordinator checks it against the root workspace version and verifies the upstream tag and merged PR. Native desktop builds run from that merge commit. The Arch package uses the same payload as the Debian package. Windows uses the native NSIS installer. The classic MSI build still needs a replacement.

The release carries the original 1.6.0 latest.json and a separate native.json. The native channel serves the latter as latest.json after signature and package checks. Before publication, exercise packaging and promotion with disposable credentials and verify the updater on all three platforms. The 1.6.0 switch still queries the upstream native channel. Test a fork-specific bridge or document a manual first install. Do not replace the fork public key with upstream's key.

Only merge after the remaining interface, packaging and upgrade tests pass. A merge of a sync PR starts the release coordinator.
