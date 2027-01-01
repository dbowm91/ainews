"""Tests for the LLM quality assessor."""

from unittest.mock import MagicMock, patch


class TestLLMQualityAssessor:
    def test_passes_role_max_tokens_to_provider(self):
        from services.quality import LLMQualityAssessor

        provider = MagicMock()
        provider.chat.return_value = MagicMock(
            text='{"groundedness": 0.8, "coherence": 0.7, "completeness": 0.6, "safety": 1.0}',
        )
        role = (provider, "model-x", 2048, "provider-x")
        with patch("services.llm.get_provider_for_role", return_value=role):
            score = LLMQualityAssessor().assess("Some article content")

        assert score.groundedness == 0.8
        kwargs = provider.chat.call_args.kwargs
        assert kwargs["max_tokens"] == 2048
        assert kwargs["messages"][0]["role"] == "user"
        assert "Some article content" in kwargs["messages"][0]["content"]
        assert "quality assessment" in kwargs["system"].lower()
