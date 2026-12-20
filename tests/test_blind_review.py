"""Unit tests for blind review packing and receipt binding."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path

from avs import blind_review, eval_schema


def dimensions():
    return {
        "aesthetic": {
            "score": 3,
            "confidence": 0.9,
            "evidence_refs": [{"time_range": [0, 1]}],
            "method": "human",
            "reason": "Balanced composition.",
        },
        "narrative": {
            "score": 3,
            "confidence": 0.85,
            "evidence_refs": [{"frame_range": [0, 24]}],
            "method": "hybrid",
            "reason": "The short beat reads clearly.",
        },
        "spatiotemporal_consistency": {
            "score": 3,
            "confidence": 0.88,
            "evidence_refs": [{"frame_range": [0, 12], "sha256": "c" * 64}],
            "method": "human",
            "reason": "No unexplained spatial jump.",
        },
        "av_sync": {
            "score": 3,
            "confidence": 0.9,
            "evidence_refs": [{"time_range": {"start": 0, "end": 1}}],
            "method": "auto",
            "reason": "Sync markers align.",
        },
        "technical_hard": {
            "score": 4,
            "confidence": 0.95,
            "evidence_refs": [{"sha256": "d" * 64}],
            "method": "auto",
            "reason": "Container and decode checks pass.",
        },
    }


def make_request(root: Path, *, media_bytes: bytes = b"SYNTHETIC-MEDIA-BYTES\x00\x01\x02"):
    media = root / "secret-title-clip.mp4"
    media.write_bytes(media_bytes)
    digest = hashlib.sha256(media_bytes).hexdigest()
    request = {
        "fingerprint": "a" * 64,
        "sha256": digest,
        "title": "SecretProject Title",
        "description": "Private local description that must not leak",
        "fragment": "fragment-7",
        "fps": 12,
        "movie": str(media),
        "component": "component-alpha",
        "priority": 7,
        "model_name": "internal-model-x",
        "generator_id": "generator-beta",
        "candidate_sources": ["source-one", "source-two"],
        "shots": [
            {
                "id": "shot-secret",
                "intent": "private shot intent",
                "start": 0,
                "end": 24,
                "frames": 24,
                "component": "component-alpha",
                "description": "private shot description",
            }
        ],
        "components": {
            "component-alpha": {
                "path": str(media),
                "description": "component private description",
                "priority": 7,
            }
        },
    }
    request_path = root / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    return request_path, media, request


class BlindReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.request_path, self.media, self.request = make_request(self.root)
        self.out_dir = self.root / "pack"
        self.manifest = blind_review.pack_blind_review(
            self.request_path, self.out_dir, salt="unit-test-salt"
        )
        self.mapping_path = blind_review.default_mapping_path(self.out_dir)

    def receipt(self, manifest=None):
        manifest = self.manifest if manifest is None else manifest
        return eval_schema.make_eval_receipt(
            blind_id=manifest["blind_id"],
            fingerprint=manifest["fingerprint"],
            media_sha256=manifest["media_sha256"],
            evaluator_id="independent_reviewer",
            dimensions=dimensions(),
            hard_gates=eval_schema.default_hard_gates(),
            unchecked=[],
            confidence=0.9,
            created_at="2026-12-19T09:00:00.000Z",
        )

    def test_pack_creates_anonymous_media_manifest_and_private_mapping(self):
        self.assertTrue(self.out_dir.is_dir())
        self.assertTrue(self.manifest["blind_id"])
        self.assertEqual(self.manifest["media_sha256"], hashlib.sha256(self.media.read_bytes()).hexdigest())
        self.assertEqual(self.manifest["fingerprint"], self.request["fingerprint"])
        self.assertEqual(self.manifest["rubric_version"], eval_schema.RUBRIC_VERSION)
        self.assertEqual(self.manifest["required_dimensions"], list(eval_schema.DIMENSIONS))
        self.assertEqual(
            self.manifest["media_path"], f"media/{self.manifest['blind_id']}.mp4"
        )

        files = sorted(
            path.relative_to(self.out_dir).as_posix()
            for path in self.out_dir.rglob("*")
            if path.is_file()
        )
        self.assertEqual(files, ["manifest.json", self.manifest["media_path"]])
        copied = self.out_dir / self.manifest["media_path"]
        self.assertEqual(copied.read_bytes(), self.media.read_bytes())
        self.assertEqual(hashlib.sha256(copied.read_bytes()).hexdigest(), self.manifest["media_sha256"])

        self.assertFalse((self.out_dir / "mapping.json").exists())
        self.assertEqual(self.mapping_path.parent, self.root / "pack.mapping")
        self.assertTrue(self.mapping_path.is_file())
        self.assertFalse(self.mapping_path.resolve().is_relative_to(self.out_dir.resolve()))
        mapping = json.loads(self.mapping_path.read_bytes())
        self.assertEqual(mapping["blind_id"], self.manifest["blind_id"])
        self.assertEqual(Path(mapping["media_path"]), self.media.resolve())
        self.assertEqual(Path(mapping["request_path"]), self.request_path.resolve())
        self.assertEqual(mapping["original_identifiers"]["title"], "SecretProject Title")
        self.assertEqual(mapping["original_identifiers"]["component"], "component-alpha")

        manifest_text = (self.out_dir / "manifest.json").read_text(encoding="utf-8")
        for secret in (
            "SecretProject Title",
            "Private local description",
            "component-alpha",
            "internal-model-x",
            "generator-beta",
            "candidate_sources",
            "secret-title-clip",
            str(self.root),
        ):
            self.assertNotIn(secret, manifest_text)
        self.assertNotIn(str(self.root).encode(), copied.read_bytes())

    def test_manifest_integrity_and_tamper_detection(self):
        manifest_path = self.out_dir / "manifest.json"
        parsed = json.loads(manifest_path.read_bytes())
        self.assertTrue(blind_review.validate_blind_manifest(parsed, pack_dir=self.out_dir)["ok"])

        tampered = copy.deepcopy(parsed)
        tampered["fingerprint"] = "f" * 64
        result = blind_review.validate_blind_manifest(tampered, pack_dir=self.out_dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("integrity" in error for error in result["errors"]))

        copied = self.out_dir / parsed["media_path"]
        original = copied.read_bytes()
        copied.write_bytes(original + b"tampered")
        result = blind_review.validate_blind_manifest(parsed, pack_dir=self.out_dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("SHA-256" in error for error in result["errors"]))
        copied.write_bytes(original)

    def test_private_mapping_binds_manifest_digest_and_rejects_resigned_tamper(self):
        receipt = self.receipt()
        mapping = json.loads(self.mapping_path.read_bytes())
        self.assertEqual(
            mapping["manifest_sha256"],
            self.manifest["integrity_sha256"],
        )
        result = blind_review.validate_eval_receipt(
            receipt,
            self.out_dir / "manifest.json",
            mapping=self.mapping_path,
        )
        self.assertTrue(result["ok"], result["errors"])

        # Tamper the manifest and recompute its self-integrity hash.  The
        # private mapping still pins the original manifest digest.
        tampered = copy.deepcopy(self.manifest)
        tampered["fingerprint"] = "f" * 64
        tampered["integrity_sha256"] = blind_review._manifest_integrity(tampered)
        tampered_receipt = self.receipt(tampered)
        tampered_manifest_path = self.root / "tampered-manifest.json"
        tampered_manifest_path.write_text(
            json.dumps(tampered), encoding="utf-8"
        )
        result = blind_review.validate_eval_receipt(
            tampered_receipt,
            tampered_manifest_path,
            mapping=self.mapping_path,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("manifest_sha256" in item for item in result["errors"]),
            result["errors"],
        )
        # Without an explicit mapping, a manifest path must still bind to its
        # sibling private mapping; a copy without one is rejected.
        result = blind_review.validate_eval_receipt(
            tampered_receipt,
            tampered_manifest_path,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("mapping" in item for item in result["errors"]),
            result["errors"],
        )
        # Parsed manifest dicts have no implicit sibling mapping location.
        # They must be explicitly bound to the private mapping; otherwise a
        # re-signed tampered manifest would be accepted.
        result = blind_review.validate_eval_receipt(
            tampered_receipt,
            tampered,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("mapping" in item for item in result["errors"]),
            result["errors"],
        )
        result = blind_review.validate_eval_receipt(
            tampered_receipt,
            tampered,
            mapping=self.mapping_path,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("manifest_sha256" in item or "fingerprint" in item for item in result["errors"]),
            result["errors"],
        )
        result = blind_review.validate_eval_receipt(
            tampered_receipt,
            tampered,
            mapping=self.mapping_path,
            require_mapping=False,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("mapping" in item or "manifest_sha256" in item for item in result["errors"]),
            result["errors"],
        )

        # A mapping whose digest is altered is also rejected.
        bad_mapping = copy.deepcopy(mapping)
        bad_mapping["manifest_sha256"] = "0" * 64
        bad_mapping_path = self.root / "bad-mapping.json"
        bad_mapping_path.write_text(json.dumps(bad_mapping), encoding="utf-8")
        result = blind_review.validate_eval_receipt(
            receipt,
            self.out_dir / "manifest.json",
            mapping=bad_mapping_path,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("manifest_sha256" in item for item in result["errors"]),
            result["errors"],
        )

        # A valid manifest path with its sibling mapping passes regardless
        # of the compatibility flag.
        result = blind_review.validate_eval_receipt(
            receipt,
            self.out_dir / "manifest.json",
            require_mapping=True,
        )
        self.assertTrue(result["ok"], result["errors"])

    def test_mapping_metadata_rewrites_are_rejected_by_integrity_binding(self):
        receipt = self.receipt()
        mapping = json.loads(self.mapping_path.read_bytes())
        self.assertEqual(
            self.manifest["mapping_sha256"],
            blind_review._mapping_binding_sha256(mapping),
        )
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping_path=self.mapping_path
        )
        self.assertTrue(result["ok"], result["errors"])

        rewrites = {
            "original_identifiers": {"title": "Replaced Title"},
            "request_path": str(self.root / "other-request.json"),
            "media_path": str(self.root / "other-media.mp4"),
            "request_sha256": "1" * 64,
            "created_at": "2026-12-19T10:00:00.000Z",
        }
        for field, replacement in rewrites.items():
            rewritten = copy.deepcopy(mapping)
            rewritten[field] = replacement
            rewritten_path = self.root / f"rewritten-{field}.json"
            rewritten_path.write_text(
                json.dumps(rewritten), encoding="utf-8"
            )
            with self.subTest(field=field):
                result = blind_review.validate_eval_receipt(
                    receipt, self.manifest, mapping_path=rewritten_path
                )
                self.assertFalse(result["ok"])
                self.assertTrue(
                    any("mapping_sha256" in item for item in result["errors"]),
                    result["errors"],
                )
                # Parsed mapping dicts with an external manifest anchor must
                # still bind the mapping metadata, not just its core ids.
                result = blind_review.validate_eval_receipt(
                    receipt,
                    self.manifest,
                    mapping=rewritten,
                    trusted_manifest_sha256=self.manifest["integrity_sha256"],
                )
                self.assertFalse(result["ok"])
                self.assertTrue(
                    any("mapping_sha256" in item for item in result["errors"]),
                    result["errors"],
                )

    def test_missing_private_mapping_is_rejected(self):
        receipt = self.receipt()
        self.mapping_path.unlink()
        result = blind_review.validate_eval_receipt(
            receipt,
            self.out_dir / "manifest.json",
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("mapping" in item for item in result["errors"]),
            result["errors"],
        )

    def test_parsed_manifest_and_mapping_require_external_trust_anchor(self):
        receipt = self.receipt()
        mapping = json.loads(self.mapping_path.read_bytes())
        mapping_digest = blind_review.mapping_sha256(mapping)
        manifest_digest = self.manifest["integrity_sha256"]

        # A parsed mapping dict is not a trust anchor by itself, even when it
        # is structurally valid and matches the parsed manifest.
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping=mapping
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("trusted digest anchor" in item or "mapping_path" in item for item in result["errors"]),
            result["errors"],
        )

        # A valid explicit mapping path remains the normal file-backed path.
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping_path=self.mapping_path
        )
        self.assertTrue(result["ok"], result["errors"])
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping=self.mapping_path
        )
        self.assertTrue(result["ok"], result["errors"])

        # External trusted digests are accepted when they match both views.
        for kwargs in (
            {"trusted_manifest_sha256": manifest_digest},
            {"trusted_mapping_sha256": mapping_digest},
            {
                "trusted_manifest_sha256": manifest_digest,
                "trusted_mapping_sha256": mapping_digest,
            },
        ):
            result = blind_review.validate_eval_receipt(
                receipt, self.manifest, mapping=mapping, **kwargs
            )
            self.assertTrue(result["ok"], (kwargs, result["errors"]))

        # Forged mapping + forged manifest cannot self-attest by agreeing.
        tampered = copy.deepcopy(self.manifest)
        tampered["fingerprint"] = "f" * 64
        tampered["integrity_sha256"] = blind_review._manifest_integrity(tampered)
        forged_receipt = self.receipt(tampered)
        forged_mapping = copy.deepcopy(mapping)
        forged_mapping.update(
            {
                "blind_id": tampered["blind_id"],
                "fingerprint": tampered["fingerprint"],
                "media_sha256": tampered["media_sha256"],
                "manifest_sha256": tampered["integrity_sha256"],
            }
        )
        result = blind_review.validate_eval_receipt(
            forged_receipt, tampered, mapping=forged_mapping
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("trusted digest anchor" in item or "mapping_path" in item for item in result["errors"]),
            result["errors"],
        )

        # A forged mapping next to the correct manifest is rejected even when
        # the forged mapping is passed as a dict.
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping=forged_mapping
        )
        self.assertFalse(result["ok"])

        # The original external anchors reject the re-signed tampered pair.
        result = blind_review.validate_eval_receipt(
            forged_receipt,
            tampered,
            mapping=forged_mapping,
            trusted_manifest_sha256=manifest_digest,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("trusted_manifest_sha256" in item for item in result["errors"]),
            result["errors"],
        )
        result = blind_review.validate_eval_receipt(
            forged_receipt,
            tampered,
            mapping=forged_mapping,
            trusted_mapping_sha256=mapping_digest,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("trusted_mapping_sha256" in item for item in result["errors"]),
            result["errors"],
        )

        # A mapping file rewritten after packing is rejected via mapping_path.
        rewritten = copy.deepcopy(mapping)
        rewritten["manifest_sha256"] = "0" * 64
        rewritten_path = self.root / "rewritten-mapping.json"
        rewritten_path.write_text(json.dumps(rewritten), encoding="utf-8")
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping_path=rewritten_path
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("manifest_sha256" in item for item in result["errors"]),
            result["errors"],
        )

        # A parsed manifest dict has no implicit mapping location; explicitly
        # requiring one must fail closed rather than raising.
        result = blind_review.validate_eval_receipt(
            receipt,
            self.manifest,
            require_mapping=True,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("mapping" in item for item in result["errors"]),
            result["errors"],
        )
        # The parsed-dict mode must require the private mapping by default,
        # not only when require_mapping=True is passed.
        result = blind_review.validate_eval_receipt(
            receipt,
            self.manifest,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("mapping" in item for item in result["errors"]),
            result["errors"],
        )
        result = blind_review.validate_eval_receipt(
            receipt,
            self.manifest,
            require_mapping=False,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("mapping" in item for item in result["errors"]),
            result["errors"],
        )

    def test_mapping_file_in_pack_is_rejected(self):
        (self.out_dir / "mapping.json").write_text("{}", encoding="utf-8")
        result = blind_review.validate_blind_manifest(self.manifest, pack_dir=self.out_dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("mapping.json" in error for error in result["errors"]))
        (self.out_dir / "mapping.json").unlink()

    def test_validate_eval_receipt_round_trip_and_binding_errors(self):
        receipt = self.receipt()
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping=self.mapping_path
        )
        self.assertTrue(result["ok"], result["errors"])
        result_path = blind_review.validate_eval_receipt(
            receipt, self.out_dir / "manifest.json"
        )
        self.assertTrue(result_path["ok"], result_path["errors"])

        for field, wrong in (
            ("blind_id", "blind_wrong"),
            ("fingerprint", "e" * 64),
            ("media_sha256", "d" * 64),
            ("rubric_version", "avs.eval_rubric.v2"),
        ):
            broken = copy.deepcopy(receipt)
            broken[field] = wrong
            result = blind_review.validate_eval_receipt(
                broken, self.manifest, mapping=self.mapping_path
            )
            self.assertFalse(result["ok"], field)
            self.assertTrue(any(field in error for error in result["errors"]))

        broken = copy.deepcopy(receipt)
        del broken["dimensions"]["av_sync"]
        result = blind_review.validate_eval_receipt(
            broken, self.manifest, mapping=self.mapping_path
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("av_sync" in error for error in result["errors"]))

    def test_hard_gate_failure_high_other_scores_is_rejected(self):
        receipt = self.receipt()
        receipt["dimensions"]["technical_hard"]["score"] = 0
        for item in receipt["hard_gates"]["items"]:
            if item["id"] == "technical.render_integrity":
                item["status"] = "fail"
                item["detail"] = "integrity failure"
        receipt["hard_gates"]["status"] = "fail"
        receipt["verdict"] = "pass"
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping=self.mapping_path
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("not allowed" in error or "cannot be hidden" in error for error in result["errors"]))
        self.assertGreater(result["hard_gates"]["mean_score"], 2.0)

        receipt["verdict"] = "hold"
        result = blind_review.validate_eval_receipt(
            receipt, self.manifest, mapping=self.mapping_path
        )
        self.assertTrue(result["ok"], result["errors"])

    def test_out_dir_existing_is_rejected_without_overwrite(self):
        before = (self.out_dir / "manifest.json").read_bytes()
        with self.assertRaisesRegex(blind_review.BlindReviewError, "already exists"):
            blind_review.pack_blind_review(self.request_path, self.out_dir, salt="other")
        self.assertEqual((self.out_dir / "manifest.json").read_bytes(), before)

    def test_mapping_path_inside_out_dir_or_existing_is_rejected(self):
        fresh = self.root / "pack2"
        with self.assertRaisesRegex(blind_review.BlindReviewError, "outside"):
            blind_review.pack_blind_review(
                self.request_path,
                fresh,
                salt="x",
                mapping_path=fresh / "mapping.json",
            )
        self.assertFalse(fresh.exists())

        fresh2 = self.root / "pack3"
        with self.assertRaisesRegex(blind_review.BlindReviewError, "already exists"):
            blind_review.pack_blind_review(
                self.request_path,
                fresh2,
                salt="x",
                mapping_path=self.mapping_path,
            )
        self.assertFalse(fresh2.exists())

    def test_traversal_escape_and_conflicting_media_are_rejected(self):
        outside = self.root.parent / "outside-synthetic.mp4"
        outside.write_bytes(b"outside")
        try:
            req = dict(self.request)
            req["movie"] = "../" + outside.name
            path = self.root / "escape.json"
            path.write_text(json.dumps(req), encoding="utf-8")
            with self.assertRaisesRegex(blind_review.BlindReviewError, "traversal"):
                blind_review.pack_blind_review(path, self.root / "escape-pack", salt="x")
            self.assertFalse((self.root / "escape-pack").exists())
        finally:
            outside.unlink(missing_ok=True)

        req = dict(self.request)
        req["media_path"] = "different.mp4"
        path = self.root / "conflict.json"
        path.write_text(json.dumps(req), encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "conflicting"):
            blind_review.pack_blind_review(path, self.root / "conflict-pack", salt="x")

        req = dict(self.request)
        req["movie"] = str(self.root.parent / "unrelated" / "secret.mp4")
        path = self.root / "outside.json"
        path.write_text(json.dumps(req), encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "escapes|resolved"):
            blind_review.pack_blind_review(path, self.root / "outside-pack", salt="x")

    def test_symlink_or_junction_is_rejected(self):
        link = self.root / "linked-request.json"
        created = False
        try:
            os.symlink(self.request_path, link)
            created = True
        except OSError:
            try:
                import _winapi

                _winapi.CreateJunction(str(self.root), str(self.root / "junction-root"))
                link = self.root / "junction-root" / "request.json"
                created = True
            except (ImportError, OSError, AttributeError):
                created = False
        if not created:
            self.skipTest("symlink/junction creation is unavailable in this environment")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "symlink|reparse|junction"):
            blind_review.pack_blind_review(link, self.root / "link-pack", salt="x")
        self.assertFalse((self.root / "link-pack").exists())

    def test_invalid_duplicate_json_and_sha_mismatch_are_rejected(self):
        dup = self.root / "dup.json"
        dup.write_text('{"movie": "a.mp4", "movie": "b.mp4"}', encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "duplicate"):
            blind_review.pack_blind_review(dup, self.root / "dup-pack", salt="x")

        invalid = self.root / "invalid.json"
        invalid.write_text('{"movie": ', encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "invalid"):
            blind_review.pack_blind_review(invalid, self.root / "invalid-pack", salt="x")

        req = dict(self.request)
        req["sha256"] = "0" * 64
        mismatch = self.root / "mismatch.json"
        mismatch.write_text(json.dumps(req), encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "SHA-256"):
            blind_review.pack_blind_review(mismatch, self.root / "mismatch-pack", salt="x")
        self.assertFalse((self.root / "mismatch-pack").exists())

    def test_manifest_leak_detection_rejects_title_in_copied_media(self):
        media = self.root / "leak-media.mp4"
        media.write_bytes(b"prefix SecretProject Title suffix")
        req = dict(self.request)
        req["movie"] = str(media)
        req["sha256"] = hashlib.sha256(media.read_bytes()).hexdigest()
        path = self.root / "leak-request.json"
        path.write_text(json.dumps(req), encoding="utf-8")
        out = self.root / "leak-pack"
        with self.assertRaisesRegex(blind_review.BlindReviewError, "leaked"):
            blind_review.pack_blind_review(path, out, salt="x")
        self.assertFalse(out.exists())

    def test_leak_scanning_covers_case_short_tokens_basename_and_candidates(self):
        cases = [
            (
                "case-insensitive title",
                "SecretProject Title",
                b"prefix secretproject title suffix",
            ),
            ("short explicit token", "q7z", b"x q7z y"),
            (
                "media basename",
                "SecretProject Title",
                b"prefix private-original-name.mp4 suffix",
            ),
            (
                "candidate source",
                "SecretProject Title",
                b"prefix private-source-alpha suffix",
            ),
            (
                "nested source",
                "SecretProject Title",
                b"prefix nested-source-beta suffix",
            ),
        ]
        for label, title, media_bytes in cases:
            media = self.root / "private-original-name.mp4"
            media.write_bytes(media_bytes)
            request = {
                "movie": str(media),
                "sha256": hashlib.sha256(media_bytes).hexdigest(),
                "fingerprint": "a" * 64,
                "title": title,
                "candidate_sources": ["private-source-alpha"],
                "nested": {"origin": "nested-source-beta"},
            }
            request_path = self.root / f"leak-{len(label)}.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            out = self.root / f"leak-pack-{len(label)}"
            with self.subTest(label=label):
                with self.assertRaisesRegex(blind_review.BlindReviewError, "leaked"):
                    blind_review.pack_blind_review(
                        request_path, out, salt="x"
                    )
                self.assertFalse(out.exists())

    def test_editorial_sheet_report_and_nested_candidate_keys_do_not_leak(self):
        cases = [
            (
                "sheet basename",
                {"sheet": str(self.root / "private-editorial-sheet-name.jpg")},
                b"prefix private-editorial-sheet-name.jpg suffix",
            ),
            (
                "report basename",
                {"report": str(self.root / "private-editorial-report-name.json")},
                b"prefix private-editorial-report-name.json suffix",
            ),
            (
                "nested sheet basename",
                {"nested": {"sheet": str(self.root / "nested-feed-name.jpg")}},
                b"prefix nested-feed-name.jpg suffix",
            ),
            (
                "nested candidates key",
                {
                    "nested": {
                        "candidates": {"private-dict-key": {"score": 1}}
                    }
                },
                b"prefix private-dict-key suffix",
            ),
        ]
        for index, (label, overrides, media_bytes) in enumerate(cases):
            folder = self.root / f"editorial-leak-{index}"
            folder.mkdir()
            media = folder / "neutral-clip.mp4"
            media.write_bytes(media_bytes)
            request = {
                "movie": str(media),
                "sha256": hashlib.sha256(media_bytes).hexdigest(),
                "fingerprint": "a" * 64,
                "title": "Neutral Title",
                **overrides,
            }
            request_path = folder / "request.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            out = folder / "pack"
            with self.subTest(label=label):
                with self.assertRaisesRegex(
                    blind_review.BlindReviewError, "leaked"
                ):
                    blind_review.pack_blind_review(
                        request_path, out, salt="x"
                    )
                self.assertFalse(out.exists())
                self.assertFalse(
                    blind_review.default_mapping_dir(out).exists()
                )

    def test_private_parent_path_segment_in_media_is_rejected(self):
        private_parent = self.root / "private-parent-7f3a9c"
        private_parent.mkdir()
        media = private_parent / "neutral-clip.mp4"
        media.write_bytes(
            b"prefix " + str(private_parent).encode("utf-8") + b" suffix"
        )
        request = {
            "movie": str(media),
            "sha256": hashlib.sha256(media.read_bytes()).hexdigest(),
            "fingerprint": "a" * 64,
            "title": "Neutral Title",
        }
        request_path = self.root / "parent-request.json"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        out = self.root / "parent-leak-pack"
        with self.assertRaisesRegex(blind_review.BlindReviewError, "leaked"):
            blind_review.pack_blind_review(request_path, out, salt="x")
        self.assertFalse(out.exists())
        self.assertFalse(
            blind_review.default_mapping_dir(out).exists(),
            "failed pack must not leave a private mapping directory",
        )

    def test_short_common_tokens_are_allowed_but_actual_short_leaks_are_rejected(self):
        cases = [
            ("title Id", {"title": "Id"}, b"ordinary-binary-payload"),
            (
                "candidate source is",
                {"title": "Normal Title", "candidate_sources": ["is"]},
                b"ordinary-binary-payload",
            ),
            ("title X", {"title": "X"}, b"ordinary-binary-payload"),
        ]
        for label, overrides, media_bytes in cases:
            folder = self.root / f"short-{len(label)}"
            folder.mkdir()
            media = folder / "synthetic-original.mp4"
            media.write_bytes(media_bytes)
            request = {
                "movie": str(media),
                "sha256": hashlib.sha256(media_bytes).hexdigest(),
                "fingerprint": "a" * 64,
                **overrides,
            }
            request_path = folder / "request.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            with self.subTest(label=label):
                manifest = blind_review.pack_blind_review(
                    request_path, folder / "pack", salt="x"
                )
                self.assertTrue(manifest["blind_id"])

        leak_folder = self.root / "short-leak"
        leak_folder.mkdir()
        leak_media = leak_folder / "neutral.mp4"
        leak_bytes = b"prefix Id suffix"
        leak_media.write_bytes(leak_bytes)
        leak_request = {
            "movie": str(leak_media),
            "sha256": hashlib.sha256(leak_bytes).hexdigest(),
            "fingerprint": "a" * 64,
            "title": "Id",
        }
        leak_request_path = leak_folder / "request.json"
        leak_request_path.write_text(json.dumps(leak_request), encoding="utf-8")
        leak_out = leak_folder / "pack"
        with self.assertRaisesRegex(blind_review.BlindReviewError, "leaked"):
            blind_review.pack_blind_review(leak_request_path, leak_out, salt="x")
        self.assertFalse(leak_out.exists())

    def test_manifest_nested_unknown_keys_traversal_and_duplicates_rejected(self):
        bad = copy.deepcopy(self.manifest)
        bad["media"]["title"] = "UniqueTitleXYZ"
        bad["integrity_sha256"] = blind_review._manifest_integrity(bad)
        result = blind_review.validate_blind_manifest(bad)
        self.assertFalse(result["ok"])
        self.assertTrue(any("unknown fields" in item for item in result["errors"]))

        bad = copy.deepcopy(self.manifest)
        bad["files"].append("../outside")
        bad["integrity_sha256"] = blind_review._manifest_integrity(bad)
        result = blind_review.validate_blind_manifest(bad)
        self.assertFalse(result["ok"])
        self.assertTrue(any("unsafe relative path" in item for item in result["errors"]))

        bad = copy.deepcopy(self.manifest)
        bad["files"].append(self.manifest["media_path"])
        bad["integrity_sha256"] = blind_review._manifest_integrity(bad)
        result = blind_review.validate_blind_manifest(bad)
        self.assertFalse(result["ok"])
        self.assertTrue(any("duplicate paths" in item for item in result["errors"]))

    def test_strict_json_overflow_duplicate_nested_and_midpath_traversal(self):
        overflow = self.root / "overflow.json"
        overflow.write_text('{"movie": 1e999}', encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "non-finite"):
            blind_review.pack_blind_review(overflow, self.root / "overflow-pack", salt="x")

        dup = self.root / "nested-dup.json"
        dup.write_text('{"movie": {"a": 1, "a": 2}}', encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "duplicate"):
            blind_review.pack_blind_review(dup, self.root / "dup-pack", salt="x")

        req = dict(self.request)
        req["movie"] = "foo/../" + self.media.name
        mid = self.root / "mid-traversal.json"
        mid.write_text(json.dumps(req), encoding="utf-8")
        with self.assertRaisesRegex(blind_review.BlindReviewError, "traversal"):
            blind_review.pack_blind_review(mid, self.root / "mid-pack", salt="x")

    def test_stale_manifest_and_receipt_are_rejected(self):
        manifest_path = self.out_dir / "manifest.json"
        receipt = self.receipt()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        created_at = eval_schema.parse_timestamp(manifest["created_at"])
        self.assertIsNotNone(created_at)
        future = created_at + timedelta(seconds=3600 + 1)
        result = blind_review.validate_eval_receipt(
            receipt, manifest_path, now=future, max_age_seconds=3600
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("stale" in error for error in result["errors"]))

    def test_pack_failure_cleans_staging_and_mapping_directory(self):
        req = dict(self.request)
        req["sha256"] = "1" * 64
        path = self.root / "bad-sha.json"
        path.write_text(json.dumps(req), encoding="utf-8")
        out = self.root / "clean-pack"
        mapping_dir = self.root / "clean-map"
        with self.assertRaises(blind_review.BlindReviewError):
            blind_review.pack_blind_review(
                path, out, salt="x", mapping_dir=mapping_dir
            )
        self.assertFalse(out.exists())
        self.assertFalse(mapping_dir.exists())
        self.assertEqual(list(self.root.glob(".*stage-*")), [])

    def test_cli_pack_and_validate_exit_codes(self):
        cli_root = self.root / "cli"
        cli_root.mkdir()
        request_path, _, _ = make_request(cli_root)
        out = self.root / "cli-pack"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = blind_review.main(
                [
                    "pack",
                    str(request_path),
                    str(out),
                    "--salt",
                    "cli-salt",
                ]
            )
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertTrue(payload["ok"])
        manifest = payload["manifest"]
        receipt = eval_schema.make_eval_receipt(
            blind_id=manifest["blind_id"],
            fingerprint=manifest["fingerprint"],
            media_sha256=manifest["media_sha256"],
            evaluator_id="reviewer_cli",
            dimensions=dimensions(),
            hard_gates=eval_schema.default_hard_gates(),
            unchecked=[],
            confidence=0.9,
            created_at="2026-12-19T09:00:00.000Z",
        )
        receipt_path = self.root / "cli-receipt.json"
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = blind_review.main(
                ["validate", str(receipt_path), str(out / "manifest.json")]
            )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(stdout.getvalue())["ok"])

        bad_receipt = copy.deepcopy(receipt)
        bad_receipt["media_sha256"] = "f" * 64
        bad_path = self.root / "cli-bad.json"
        bad_path.write_text(json.dumps(bad_receipt), encoding="utf-8")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = blind_review.main(
                ["validate", str(bad_path), str(out / "manifest.json")]
            )
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout.getvalue())["ok"])

    def test_cli_pack_allows_common_two_character_token_and_rejects_parent_leak(self):
        cli_root = self.root / "cli-short"
        cli_root.mkdir()
        request_path, _, _ = make_request(cli_root, media_bytes=b"neutral-bytes")
        request = json.loads(request_path.read_text(encoding="utf-8"))
        request["title"] = "Id"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        out = cli_root / "pack"
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "avs.blind_review",
                "pack",
                str(request_path),
                str(out),
                "--salt",
                "cli-short",
            ],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertTrue(json.loads(completed.stdout)["ok"])

        leak_parent = cli_root / "private-parent-7f3a9c"
        leak_parent.mkdir()
        leak_media = leak_parent / "neutral.mp4"
        leak_media.write_bytes(b"prefix " + str(leak_parent).encode("utf-8"))
        leak_request = json.loads(request_path.read_text(encoding="utf-8"))
        leak_request["movie"] = str(leak_media)
        leak_request["sha256"] = hashlib.sha256(leak_media.read_bytes()).hexdigest()
        leak_request_path = cli_root / "leak-request.json"
        leak_request_path.write_text(json.dumps(leak_request), encoding="utf-8")
        leak_out = cli_root / "leak-pack"
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "avs.blind_review",
                "pack",
                str(leak_request_path),
                str(leak_out),
                "--salt",
                "cli-short",
            ],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
        self.assertFalse(json.loads(completed.stdout)["ok"])
        self.assertFalse(leak_out.exists())


if __name__ == "__main__":
    unittest.main()
