import os

HERE = os.path.dirname(os.path.abspath(__file__))
SERVICES = os.path.dirname(HERE)


def _workspace_root():
    probe = HERE
    for _ in range(12):
        if os.path.isdir(os.path.join(probe, "contracts")) and os.path.isdir(os.path.join(probe, "harmony_native")):
            return probe
        probe = os.path.dirname(probe)
    raise RuntimeError("workspace root not found")


ROOT = _workspace_root()
BUILD_TASKS = os.path.dirname(ROOT)
BUILDER = ROOT
ARTIFACT_DIR = os.path.join(BUILDER, "v2_pipeline", "builder", "artifacts")
DB_PATH = os.path.join(ARTIFACT_DIR, "ls_corpus.db")
VECTORS_PATH = os.path.join(ARTIFACT_DIR, "vectors.f32")
FIXTURE_DIR = os.path.join(HERE, "fixtures")
MODEL_PATH = os.path.join(ROOT, "harmony_native", "entry", "src", "main", "resources",
                          "rawfile", "embedding", "bge-small-zh.ms")
