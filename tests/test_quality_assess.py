"""Tests for the LLM quality assessor."""

from unittest.mock import MagicMock, patch


class TestLLMQualityAssessor:
    def test_passes_role_max_tokens_to_provider(self):
        from services.quality import LLMQualityAssessor

        provider = MagicMock()
        provider.complete.return_value = MagicMock(
            text='{"groundedness": 0.8, "coherence": 0.7, "completeness": 0.6, "safety": 1.0}',
        )
        role = (provider, "model-x", 2048, "provider-x")
        with patch("services.llm.get_provider_for_role", return_value=role):
            score = LLMQualityAssessor().assess("Some article content")

        assert score.groundedness == 0.8
        assert provider.complete.call_args.kwargs["max_tokens"] == 2048
