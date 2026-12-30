from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.language_models import BaseChatModel
from langchain_core.embeddings import Embeddings
from app.config import settings


def get_llm(temperature: float = 0.1, streaming: bool = False) -> BaseChatModel:
    """Return configured LLM based on settings."""
    provider = settings.LLM_PROVIDER.lower()

    if provider == "openai":
        if not settings.OPENAI_API_KEY:
            raise RuntimeError("LLM provider unavailable")
        return ChatOpenAI(
            model=settings.OPENAI_MODEL,
            api_key=settings.OPENAI_API_KEY,
            temperature=temperature,
            streaming=streaming,
            request_timeout=30.0,
            max_tokens=4096,
            max_retries=2,
        )
    elif provider == "gemini":
        if not settings.GEMINI_API_KEY:
            raise RuntimeError("LLM provider unavailable")
        return ChatGoogleGenerativeAI(
            model=settings.GEMINI_MODEL,
            google_api_key=settings.GEMINI_API_KEY,
            temperature=temperature,
            max_output_tokens=4096,
        )
    elif provider == "ollama":
        return ChatOpenAI(
            model=settings.OLLAMA_MODEL,
            base_url=f"{settings.OLLAMA_BASE_URL}/v1",
            api_key="ollama",
            temperature=temperature,
            streaming=streaming,
            request_timeout=30.0,
            max_tokens=4096,
        )
    else:
        raise RuntimeError("LLM provider unavailable")


def get_embeddings() -> Embeddings:
    """Return configured embedding model."""
    provider = settings.LLM_PROVIDER.lower()

    if provider == "openai" and settings.OPENAI_API_KEY:
        return OpenAIEmbeddings(
            model=settings.EMBEDDING_MODEL,
            api_key=settings.OPENAI_API_KEY,
        )
    elif provider == "gemini" and settings.GEMINI_API_KEY:
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        return GoogleGenerativeAIEmbeddings(
            model="models/embedding-001",
            google_api_key=settings.GEMINI_API_KEY,
        )
    # Fallback mock for development without valid API keys
    raise RuntimeError("Embedding provider unavailable")
