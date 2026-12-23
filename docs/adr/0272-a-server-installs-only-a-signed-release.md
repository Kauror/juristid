# ADR 0272: A server installs only a signed release

**Status:** accepted 23.12.2026. The format and its check; the workflow that signs, and the updater that installs, are
changes of their own.

## Context

Juristid will run on a server that neither its owner nor its developers can sign in to. An approved version has to get
there by itself, and the server must be able to tell an approved version from anything else. The repository and its
releases are public, so where a file came from proves nothing.

`release-image.yml` already builds, scans and records an image, and `juristid-verify-release-artifact.sh` proves the
archive is that image. Nothing in the artifact says that somebody approved it, or what it may be installed over.

## Decision

1. **One signed document, `release.json`.** The server believes nothing about a release that is not in it: the image's
   id, size and SHA-256, the revision, which running versions it may follow, its migrations, its data steps, its kind
   and time, and the version of the host's own files it needs. `scripts/ci/release_json.py` writes it from the release
   manifest.
2. **An SSH signature over its exact bytes** (`ssh-keygen -Y`). OpenSSH is on every server, needs no service and no
   network, and the public keys are one small file. The signature is checked before anything in the document is read.
3. **Two classes, `test` and `live`,** in the signer's name, in the signature's namespace and in the document. A
   server accepts its own class only. Several live keys may be listed: the one in use and a spare kept offline.
4. **Sequence numbers only go up,** and a release names the versions it may follow. An old signed release, offered
   again, is refused.
5. **The way back is a release too:** a higher sequence number, the previous image, no migrations, urgent. It is
   prepared together with the release it takes back, and only where the previous version is proven to work on the new
   schema and no data step ran. It never restores a backup, so it never loses anybody's work.
6. **The document has one form:** sorted keys, two spaces, no unknown field. A repeated key or an added byte is a
   refusal. An `ordinary` release that migrates must be proven to go back, and it never carries data steps; anything else needs a chosen time.
7. **The two sides share their tests.** The builder runs in Python on GitHub, the check in bash and jq on the server,
   which has no Python. `tests/test_release_json.py` puts the same good and bad documents through both.

8. **An archive anybody can download holds nothing of ours that is not public already:** `scripts/ci/image_is_public.py` reads
   every layer of it before a release is saved.

A release that needs newer host files gives its own exit status (3): the server waits, and nothing is wrong.

## Alternatives

* *GitHub's build attestations.* They prove which workflow made a file, not that a person approved it, and add a
  program and a trust file to the server.
* *A checksum on the release page.* Whoever can change the file can change the checksum.
* *Python on the server.* One more thing to install and update there, for one document.

## Consequences

The server needs `jq` and OpenSSH 8.2 or newer. Whoever holds a live private key can install on the live server, so the
key's storage and the approval in front of it are decided with the signing workflow. Nothing uses any of this yet.
