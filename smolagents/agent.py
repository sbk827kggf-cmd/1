import cv2

from smolagents import (
    CodeAgent,
    DuckDuckGoSearchTool,
    LiteLLMModel,
    VisitWebpageTool,
    tool,
)


@tool
def read_file(file_name: str) -> str:
    """Read and return the contents of a text file.

    Args:
        file_name: The name of the file to read.
    """
    with open(file_name, "r", encoding="utf-8") as file:
        return file.read()


@tool
def read_qr_code(file_name: str) -> str:
    """Read and decode a QR code from an image file.

    Args:
        file_name: The name of the image file to read.
    """
    image = cv2.imread(file_name)
    if image is None:
        return "Could not read the image file."

    text, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
    return text or "No QR code was found."


model = LiteLLMModel(
    model_id="ollama_chat/qwen3",
    api_base="http://localhost:11434",
    num_ctx=8192,
)

agent = CodeAgent(
    tools=[
        read_file,
        read_qr_code,
        DuckDuckGoSearchTool(),
        VisitWebpageTool(),
    ],
    model=model,
)

agent.run(
    "Use web_search to find the official Python About page. Then use "
    "visit_webpage to read https://www.python.org/about/. After using both "
    "tools, tell me what Python is in one sentence."
)
