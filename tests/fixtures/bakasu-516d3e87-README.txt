Exact upstream blobs from parent-retained complete bare repository:
/home/public-builder/Downloads/gki-bootloop-20261102/refresh842/audit/bakasu-candidate.git
Parent production discover observed main 516d3e87fbc986ccefdde2c2765f1700612441a9
on 2026-11-02, after run842. This is NOT the unretained failed-run snapshot.
Count 4557; reachable tag v4.2.0-rc3 at 239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb.
Old d5e9e025b8b49155f8014684d64c91742b465f65 is an ancestor; history is complete.
Gzip mtime 0. JSON retains exact UTF-8 Git blobs and individual SHA256s.
Includes seven original proof files, native preinit and runner/UAPI dependency
closure, priority inputs, new inode/BTF objects and file wrapper. The 36 additional
recursively included local headers and kernel/Kconfig complete the 114-file proof.
Kconfig is bound for the source-compatible new priority UID guard. The UAPI symlink
is captured as link text, never dereferenced. No binaries/calibration evidence.
Modes are retained for every file: 113 regular 100644 files and one 120000 link.
Kernel diff adds BTF inode lookup and preserves upstream initialization/error
handling and file-wrapper behavior. Module-only BTF branch remains upstream.
Integration/lifecycle tests reuse exact retained A12 run834 common/SUSFS bytes;
their Git transport and calibration records are synthetic, not upstream proof.
