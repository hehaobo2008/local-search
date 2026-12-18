from pathlib import Path

from .hash_utils import read_json, sha256_file

PC_ONNX_SHA256 = "69a0b846f4f116b5e6aabf9546ea6754d02264f3211a13a1bd69b31b8040749a"
PC_TOKENIZER_SHA256 = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"
MOBILE_MODEL_FILENAME = "bge-small-zh.ms"


def verify_pc_model(model_dir: Path, manifest_path: Path) -> dict:
    manifest = read_json(manifest_path)
    expected = {item["file"]: item["sha256"] for item in manifest["files"]}
    actual = {}
    matches = {}
    missing = []
    for relative, expected_hash in expected.items():
        path = model_dir / relative
        if not path.is_file():
            missing.append(relative)
            continue
        actual[relative] = sha256_file(path)
        matches[relative] = actual[relative] == expected_hash
    model_path = model_dir / "onnx" / "model.onnx"
    tokenizer_path = model_dir / "tokenizer.json"
    return {
        "model_dir": str(model_dir),
        "manifest_path": str(manifest_path),
        "expected": expected,
        "actual": actual,
        "matches": matches,
        "missing": missing,
        "onnx_matches": matches.get("onnx/model.onnx", False),
        "tokenizer_matches": matches.get("tokenizer.json", False),
        "onnx_sha256": actual.get("onnx/model.onnx", ""),
        "tokenizer_sha256": actual.get("tokenizer.json", ""),
        "pinned_onnx_sha256": PC_ONNX_SHA256,
        "pinned_tokenizer_sha256": PC_TOKENIZER_SHA256,
        "model_path_exists": model_path.is_file(),
        "tokenizer_path_exists": tokenizer_path.is_file(),
    }


def verify_mobile_model(embedding_dir: Path, manifest_path: Path) -> dict:
    manifest = read_json(manifest_path)
    candidates = [embedding_dir / MOBILE_MODEL_FILENAME, embedding_dir / "model.ms"]
    model_path = next((path for path in candidates if path.is_file()), None)
    expected_sha256 = manifest.get("modelSha256", "")
    expected_bytes = manifest.get("modelBytes", 0)
    if model_path is None:
        return {
            "status": "missing_model_bytes",
            "expected_sha256": expected_sha256,
            "expected_bytes": expected_bytes,
            "model_path": "",
            "actual_sha256": "",
            "actual_bytes": 0,
            "sha256_matches": False,
            "bytes_match": False,
            "manifest_path": str(manifest_path),
            "note": "MindSpore Lite device model bytes are not present in this checkout",
        }
    actual_sha256 = sha256_file(model_path)
    actual_bytes = model_path.stat().st_size
    return {
        "status": "verified",
        "expected_sha256": expected_sha256,
        "expected_bytes": expected_bytes,
        "model_path": str(model_path),
        "actual_sha256": actual_sha256,
        "actual_bytes": actual_bytes,
        "sha256_matches": actual_sha256 == expected_sha256,
        "bytes_match": actual_bytes == expected_bytes,
        "manifest_path": str(manifest_path),
        "note": "",
    }