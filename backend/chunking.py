"""Split document pages into chunks with LangChain's RecursiveCharacterTextSplitter.

Each PDF page becomes a LangChain `Document` (page text plus metadata). The
splitter cuts pages into chunks of about 1,000 characters with 200 characters
of overlap, preferring to break at a paragraph, then a line, then a sentence,
then a word. Every chunk keeps its page's metadata and gets a chunk_id such as
"p3-c2" (page 3, chunk 2), which the app shows in citations.
"""
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200


def make_splitter(chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP):
    return RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
        keep_separator="end",
        strip_whitespace=True,
    )


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Split one piece of text into chunks."""
    return make_splitter(chunk_size, overlap).split_text(text.strip())


def split_pages(pages: list[Document], chunk_size: int = CHUNK_SIZE,
                overlap: int = CHUNK_OVERLAP) -> list[Document]:
    """Split page Documents into chunk Documents, numbering the chunks per page."""
    splitter = make_splitter(chunk_size, overlap)
    chunks = []
    for page in pages:
        number = page.metadata["page_number"]
        for index, text in enumerate(splitter.split_text(page.page_content.strip()), 1):
            chunks.append(Document(page_content=text, metadata={
                **page.metadata, "chunk_id": f"p{number}-c{index}"}))
    return chunks
