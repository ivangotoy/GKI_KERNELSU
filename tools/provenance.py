#!/usr/bin/env python3
"""Record what was built: the snapshot commits, inputs and verified outputs.

image    write gki-provenance.json for the ZIP from the pins and the verified Image
package  add the final ZIP identity and write the external <artifact>.provenance.json
"""
import argparse
import hashlib
import json
import os
import pathlib
import zipfile


def digest(path: pathlib.Path) -> dict:
    data = path.read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    image = commands.add_parser("image")
    image.add_argument("--family", required=True)
    image.add_argument("--artifact", required=True)
    image.add_argument("--workspace", type=pathlib.Path, required=True)
    image.add_argument("--inventory", type=pathlib.Path, required=True)
    image.add_argument("--repository-commit", required=True)
    image.add_argument("--field", action="append", default=[], metavar="KEY=VALUE")
    image.add_argument("--output", type=pathlib.Path, required=True)
    package = commands.add_parser("package")
    package.add_argument("--record", type=pathlib.Path, required=True)
    package.add_argument("--zip", type=pathlib.Path, required=True)
    package.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if args.command == "image":
        pins = json.loads((args.workspace / "upstreams.json").read_text())["families"][args.family]
        record = {
            "schema_version": 1,
            "family": args.family,
            "artifact": args.artifact,
            "repository_commit": args.repository_commit,
            "kernel_version": pins["kernel_version"],
            "components": {name.lower(): item for name, item in sorted(pins["components"].items())},
            "resolved_manifest": digest(args.workspace / "manifests" / f"{args.family}.xml"),
            "verified_image": json.loads(args.inventory.read_text()),
            "build": dict(sorted(field.split("=", 1) for field in args.field)),
        }
    else:
        record = json.loads(args.record.read_text())
        with zipfile.ZipFile(args.zip) as archive:
            record["flash_zip"] = {"filename": args.zip.name, **digest(args.zip),
                                   "inventory": sorted(archive.namelist())}
    # The package record lands next to the ZIP outside the build tree: write it under a staging name and
    # publish it with a hard link, which refuses an existing output like open("x") did.
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    partial = args.output.with_name(args.output.name + ".partial")
    try:
        with partial.open("w") as stream:
            stream.write(text)
        os.link(partial, args.output)
    finally:
        partial.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
