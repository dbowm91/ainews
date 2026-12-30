"""Tests for the model convention validator."""

from scripts.validate_models import check_models


def test_detects_missing_nullable_false_with_nested_type_call(tmp_path):
    model = tmp_path / "model.py"
    model.write_text(
        "import db\n"
        "class Example:\n"
        "    created_at = db.Column(db.String(50), server_default=db.func.now())\n"
    )

    violations = check_models([model])

    assert len(violations) == 1
    assert "created_at" in violations[0]
    assert "nullable=False" in violations[0]


def test_accepts_nullable_false_with_nested_type_call(tmp_path):
    model = tmp_path / "model.py"
    model.write_text(
        "import db\n"
        "class Example:\n"
        "    name = db.Column(db.String(50), server_default=\"x\", nullable=False)\n"
    )

    assert check_models([model]) == []
