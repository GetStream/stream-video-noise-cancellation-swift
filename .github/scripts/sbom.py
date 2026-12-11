#!/usr/bin/env python3
"""Writes the CycloneDX SBOM of a StreamVideoNoiseCancellation release.

The framework is built in a private repository and statically links Krisp's
noise cancellation SDK, which ships as a closed binary, and Krisp's model
weights (*.kw). This reads the released zip, hashes each framework binary and
model file, and finds the vendor code by the symbol names it leaves in the
binaries. Their versions are not in the binaries, so the Krisp SDK version is
only recorded when it is passed in.

  sbom.py --zip StreamVideoNoiseCancellation.xcframework.zip --version 1.0.4 \
      [--krisp-version X.Y.Z] --repository https://github.com/... --output out.cdx.json
"""

import argparse
import datetime
import hashlib
import json
import os
import sys
import uuid
import zipfile

NAME = "StreamVideoNoiseCancellation"
STREAM = {"name": "Stream.io Inc", "url": ["https://getstream.io"]}
KRISP = {"name": "Krisp Technologies, Inc.", "url": ["https://krisp.ai"]}
# Strings each vendored library leaves in the framework binary.
MARKERS = {
    "krisp-audio-sdk": [b"krisp_audio_sdk", b"N5KRISP15NOISE_CANCELLER"],
    "kissfft": [b"FFT_KISS"],
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def evidence(markers):
    return {"identity": [{
        "field": "name",
        "confidence": 0.8,
        "methods": [{
            "technique": "binary-analysis",
            "confidence": 0.8,
            "value": "Strings in the framework binary: " + ", ".join(marker.decode() for marker in markers),
        }],
    }]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--zip", required=True, help="the released xcframework zip")
    parser.add_argument("--version", required=True)
    parser.add_argument("--krisp-version", default="", help="the Krisp SDK version the build linked, if known")
    parser.add_argument("--repository", required=True, help="URL of this repository")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    with open(args.zip, "rb") as archive_file:
        zip_hash = sha256(archive_file.read())

    binaries = []
    models = {}
    found = {}
    with zipfile.ZipFile(args.zip) as archive:
        for entry in sorted(archive.namelist()):
            parts = entry.split("/")
            if len(parts) != 4 or parts[2] != f"{NAME}.framework" or entry.endswith("/"):
                continue
            slice_name, file_name = parts[1], parts[3]
            data = archive.read(entry)
            if file_name == NAME:
                binaries.append({
                    "type": "file",
                    "bom-ref": f"binary:{slice_name}",
                    "name": f"{slice_name}/{NAME}.framework/{NAME}",
                    "hashes": [{"alg": "SHA-256", "content": sha256(data)}],
                })
                for component_name, markers in MARKERS.items():
                    present = [marker for marker in markers if marker in data]
                    if present:
                        found.setdefault(component_name, set()).update(present)
            elif file_name.endswith(".kw"):
                models.setdefault(file_name, set()).add(sha256(data))

    if not binaries:
        sys.exit(f"sbom: no {NAME}.framework binary in {args.zip}")

    components = list(binaries)
    linked = []
    if "krisp-audio-sdk" in found:
        krisp = {
            "type": "library",
            "bom-ref": "krisp-audio-sdk",
            "supplier": KRISP,
            "name": "krisp-audio-sdk",
            "description": "Krisp noise cancellation SDK, a closed-source binary linked statically into the framework",
            "externalReferences": [{"type": "website", "url": "https://krisp.ai"}],
            "evidence": evidence(sorted(found["krisp-audio-sdk"])),
        }
        if args.krisp_version:
            krisp["version"] = args.krisp_version
        components.append(krisp)
        linked.append("krisp-audio-sdk")
    if "kissfft" in found:
        components.append({
            "type": "library",
            "bom-ref": "kissfft",
            "name": "kissfft",
            "description": "KISS FFT, inside the Krisp SDK. Its version is unknown.",
            "purl": "pkg:github/mborgerding/kissfft",
            "externalReferences": [{"type": "vcs", "url": "https://github.com/mborgerding/kissfft"}],
            "evidence": evidence(sorted(found["kissfft"])),
        })
        linked.append("kissfft")
    model_refs = []
    for file_name, hashes in sorted(models.items()):
        for index, digest in enumerate(sorted(hashes)):
            ref = f"model:{file_name}" + (f":{index}" if len(hashes) > 1 else "")
            components.append({
                "type": "machine-learning-model",
                "bom-ref": ref,
                "supplier": KRISP,
                "name": file_name,
                "description": "Krisp noise cancellation model weights, bundled in the framework",
                "hashes": [{"alg": "SHA-256", "content": digest}],
            })
            model_refs.append(ref)

    root = {
        "type": "framework",
        "bom-ref": NAME,
        "supplier": STREAM,
        "name": NAME,
        "version": args.version,
        "purl": f"pkg:swift/github.com/getstream/stream-video-noise-cancellation-swift@{args.version}",
        "licenses": [{"license": {"name": "Stream.io Source Code License Agreement (LICENSE in the xcframework)"}}],
        "hashes": [{"alg": "SHA-256", "content": zip_hash}],
        "externalReferences": [{"type": "vcs", "url": args.repository}],
        "properties": [{"name": "io.getstream:file", "value": os.path.basename(args.zip)}],
    }
    bom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "lifecycles": [{"phase": "post-build"}],
            "tools": {"components": [{
                "type": "application",
                "name": ".github/scripts/sbom.py",
                "externalReferences": [{"type": "vcs", "url": args.repository}],
            }]},
            "component": root,
            "supplier": STREAM,
        },
        "components": components,
        "dependencies": [{"ref": NAME, "dependsOn": [item["bom-ref"] for item in binaries] + model_refs}]
        + [{"ref": item["bom-ref"], "dependsOn": linked} for item in binaries]
        + [{"ref": ref} for ref in linked + model_refs],
    }
    with open(args.output, "w", encoding="utf-8") as out:
        json.dump(bom, out, indent=2)
        out.write("\n")
    print(f"sbom: wrote {args.output}: {len(components)} components", file=sys.stderr)


if __name__ == "__main__":
    main()
