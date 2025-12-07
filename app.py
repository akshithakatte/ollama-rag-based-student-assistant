import os
# Suppress TensorFlow oneDNN messages
os.environ['TF_ENABLE_ONEDNN_OPTS'] = '0'

import io
import tempfile
from typing import List

import streamlit as st
from pypdf import PdfReader
import docx2txt

from sentence_transformers import SentenceTransformer
import faiss
import numpy as np

from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_community.vectorstores import FAISS as LCFAISS

from langchain_core.prompts import PromptTemplate
from langchain_core.runnables import RunnablePassthrough
from langchain_core.output_parsers import StrOutputParser

# LLMs (local)
from langchain_ollama import OllamaLLM


# -----------------------------
# Helpers: Document Loading
# -----------------------------

def extract_text_from_pdf(file_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(file_bytes))
    text = ""
    for page in reader.pages:
        text += page.extract_text() or ""
    return text


def extract_text_from_docx(file_bytes: bytes) -> str:
    with tempfile.NamedTemporaryFile(delete=False, suffix=".docx") as tmp:
        tmp.write(file_bytes)
        tmp.flush()
        text = docx2txt.process(tmp.name)
    return text


def extract_text(file) -> str:
    file_bytes = file.read()
    if file.name.lower().endswith(".pdf"):
        return extract_text_from_pdf(file_bytes)
    elif file.name.lower().endswith(".docx"):
        return extract_text_from_docx(file_bytes)
    elif file.name.lower().endswith(".txt"):
        return file_bytes.decode("utf-8", errors="ignore")
    else:
        raise ValueError("Unsupported file type. Please upload PDF, DOCX, or TXT.")


# -----------------------------
# Embeddings + FAISS
# -----------------------------

@st.cache_resource(show_spinner=False)
def get_embedding_model():
    # Offline sentence-transformers model
    model_name = "sentence-transformers/all-MiniLM-L6-v2"
    return HuggingFaceEmbeddings(model_name=model_name)


def build_vectorstore(text: str):
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=800,
        chunk_overlap=200,
        length_function=len
    )
    docs = splitter.create_documents([text])
    embeddings = get_embedding_model()
    vectorstore = LCFAISS.from_documents(docs, embeddings)
    return vectorstore


# -----------------------------
# LLM Setup (Offline)
# -----------------------------

def get_llm():
    try:
        return OllamaLLM(model="gemma3")
    except Exception as e:
        if "11434" in str(e) or "connection" in str(e).lower():
            raise ValueError("Ollama is not running. Please:\n1. Install Ollama from https://ollama.ai/\n2. Run 'ollama serve' in terminal\n3. Run 'ollama pull gemma3'")
        raise ValueError(f"Ollama error: {e}")


# -----------------------------
# Prompts
# -----------------------------

SUMMARY_PROMPT_TEMPLATE = """
You are an expert academic summarizer. Read the following document text and provide a comprehensive summary of the actual content.

Focus on:
- Main topics and themes discussed
- Key information and facts
- Important concepts and their explanations
- Overall message and conclusions

Write in clear, concise paragraphs that capture the essence of the content. Use simple language suitable for students.

Document Text:
{document_text}

Summary:"""

QA_PROMPT_TEMPLATE = """
You are a helpful question-answering assistant for students.
Use ONLY the context provided from the document to answer the question.
If the answer is not found within the context, answer to the question in the most appropriate way based on the question asked , not neccesarily it should be from the document, like a normal conversation.
if the question is negative , then motivate the user .

Context:
{context}

Question:
{question}

Answer in simple language:
"""

QUESTION_PAPER_PROMPT_TEMPLATE = """
You are an expert exam question paper creator for students.

Based strictly on the document content below, generate:
- 5 Multiple Choice Questions (MCQs). Each MCQ must have:
  - Question
  - 4 options: A, B, C, D
  - Clearly mention the correct answer option.
- 5 Short Answer Questions (2-3 lines expected answer).
- 5 Long Answer Questions (detailed descriptive answers expected).

Cover important concepts and maintain a mix of easy, medium, and hard difficulty.

Document:
{document_text}
"""

TRANSLATION_PROMPT_TEMPLATE = """
You are a professional translator. Translate the following text from {source_language} to {target_language}.

Requirements:
- Maintain the original meaning and context
- Use natural, fluent language in the target language
- Preserve formatting and structure
- For technical terms, use appropriate equivalents in the target language
- If no direct equivalent exists, keep the original term in parentheses

Text to translate:
{text}

Translation:"""


# -----------------------------
# RAG: QA Chain
# -----------------------------

def get_qa_chain(vectorstore, llm):
    retriever = vectorstore.as_retriever(
        search_type="similarity",
        search_kwargs={"k": 4}
    )

    prompt = PromptTemplate(
        input_variables=["context", "question"],
        template=QA_PROMPT_TEMPLATE
    )

    # Create the chain using LCEL
    chain = (
        {"context": retriever | (lambda docs: "\n\n".join([d.page_content for d in docs])), "question": RunnablePassthrough()}
        | prompt
        | llm
        | StrOutputParser()
    )
    
    return chain


# -----------------------------
# Summarization
# -----------------------------

def summarize_document(llm, document_text: str) -> str:
    prompt = PromptTemplate(
        input_variables=["document_text"],
        template=SUMMARY_PROMPT_TEMPLATE
    )
    # To avoid context overflow, you can truncate long docs:
    truncated = document_text[:8000]
    chain = prompt | llm | StrOutputParser()
    return chain.invoke({"document_text": truncated})


# -----------------------------
# Question Paper Generator
# -----------------------------

def generate_question_paper(llm, document_text: str) -> str:
    prompt = PromptTemplate(
        input_variables=["document_text"],
        template=QUESTION_PAPER_PROMPT_TEMPLATE
    )
    truncated = document_text[:8000]
    chain = prompt | llm | StrOutputParser()
    return chain.invoke({"document_text": truncated})


# -----------------------------
# Translation Function
# -----------------------------

def translate_text(llm, text: str, source_language: str, target_language: str) -> str:
    prompt = PromptTemplate(
        input_variables=["source_language", "target_language", "text"],
        template=TRANSLATION_PROMPT_TEMPLATE
    )
    chain = prompt | llm | StrOutputParser()
    return chain.invoke({
        "source_language": source_language,
        "target_language": target_language,
        "text": text
    })


# -----------------------------
# Streamlit UI
# -----------------------------

def main():
    st.set_page_config(page_title="Student GenAI Doc Assistant", layout="wide")
    st.title("📚 Student Generative AI – Document Assistant (Offline)")

    st.markdown(
        "Upload a document, then **summarize**, **ask questions**, and **generate a question paper** – all using local models."
    )

    # Sidebar: LLM choice
    st.sidebar.header("⚙️ Settings")

    st.sidebar.info("🚀 **Ollama Setup Required**\n\n1. Install from https://ollama.ai/\n2. Run: `ollama serve`\n3. Run: `ollama pull gemma3`")

    if st.sidebar.button("Initialize LLM"):
        try:
            llm = get_llm()
            st.session_state["llm"] = llm
            st.sidebar.success("LLM initialized successfully ✅")
        except Exception as e:
            st.sidebar.error(f"Error initializing LLM: {e}")

    uploaded_file = st.file_uploader(
        "Upload a PDF / DOCX / TXT file",
        type=["pdf", "docx", "txt"]
    )

    if "document_text" not in st.session_state:
        st.session_state["document_text"] = None
    if "vectorstore" not in st.session_state:
        st.session_state["vectorstore"] = None

    if uploaded_file is not None:
        st.info(f"File uploaded: **{uploaded_file.name}**")
        if st.button("📄 Extract & Index Document"):
            with st.spinner("Extracting text..."):
                try:
                    text = extract_text(uploaded_file)
                except Exception as e:
                    st.error(f"Error extracting text: {e}")
                    return

            if not text.strip():
                st.error("No text found in the document.")
                return

            st.session_state["document_text"] = text

            with st.spinner("Building embeddings & FAISS index..."):
                try:
                    vectorstore = build_vectorstore(text)
                    st.session_state["vectorstore"] = vectorstore
                    st.success("Document indexed successfully ✅")
                except Exception as e:
                    st.error(f"Error building vectorstore: {e}")
                    return

    # Only show features if doc + llm ready
    if st.session_state.get("document_text") and st.session_state.get("vectorstore") and st.session_state.get("llm"):
        llm = st.session_state["llm"]
        document_text = st.session_state["document_text"]
        vectorstore = st.session_state["vectorstore"]

        tab1, tab2, tab3, tab4 = st.tabs(["📌 Summarize", "💬 Ask Questions", "📝 Question Paper", "🌐 Translate"])

        # ----------------- Tab 1: Summarization -----------------
        with tab1:
            st.subheader("📌 Document Summary")
            if st.button("Generate Summary"):
                with st.spinner("Summarizing document..."):
                    try:
                        summary = summarize_document(llm, document_text)
                        st.session_state["current_summary"] = summary
                        st.markdown("### Summary")
                        st.write(summary)
                    except Exception as e:
                        st.error(f"Error during summarization: {e}")
            
            # Translation options for summary
            if "current_summary" in st.session_state and st.session_state["current_summary"]:
                st.markdown("---")
                st.subheader("🌐 Translate Summary")
                
                col1, col2 = st.columns(2)
                with col1:
                    source_lang = st.selectbox(
                        "From Language",
                        ["English", "Hindi", "Kannada", "Telugu", "Marathi", "Tamil", "Bengali", "Gujarati", "Punjabi", "Malayalam"],
                        index=0
                    )
                
                with col2:
                    target_lang = st.selectbox(
                        "To Language",
                        ["Hindi", "Kannada", "Telugu", "Marathi", "Tamil", "Bengali", "Gujarati", "Punjabi", "Malayalam", "English"],
                        index=0
                    )
                
                if st.button("Translate Summary"):
                    with st.spinner("Translating summary..."):
                        try:
                            translated_summary = translate_text(
                                llm, 
                                st.session_state["current_summary"], 
                                source_lang, 
                                target_lang
                            )
                            st.markdown(f"### Translated Summary ({target_lang})")
                            st.write(translated_summary)
                        except Exception as e:
                            st.error(f"Error during translation: {e}")

        # ----------------- Tab 2: QA Chatbot -----------------
        with tab2:
            st.subheader("💬 Ask Questions from the Document")
            question = st.text_input("Enter your question:")

            if "chat_history" not in st.session_state:
                st.session_state["chat_history"] = []

            if st.button("Get Answer"):
                if not question.strip():
                    st.warning("Please enter a question.")
                else:
                    with st.spinner("Thinking..."):
                        try:
                            qa_chain = get_qa_chain(vectorstore, llm)
                            answer = qa_chain.invoke(question)
                            st.session_state["chat_history"].append(("You", question))
                            st.session_state["chat_history"].append(("Bot", answer))
                        except Exception as e:
                            st.error(f"Error during QA: {e}")

            if st.session_state["chat_history"]:
                st.markdown("### Chat History")
                for sender, msg in st.session_state["chat_history"]:
                    if sender == "You":
                        st.markdown(f"**🧑‍🎓 {sender}:** {msg}")
                    else:
                        st.markdown(f"**🤖 {sender}:** {msg}")

        # ----------------- Tab 3: Question Paper -----------------
        with tab3:
            st.subheader("📝 Question Paper Generator")
            st.markdown("Generate MCQs, short and long questions based on the document.")

            if st.button("Generate Question Paper"):
                with st.spinner("Generating question paper..."):
                    try:
                        qp = generate_question_paper(llm, document_text)
                        st.markdown("### Generated Question Paper")
                        st.write(qp)
                    except Exception as e:
                        st.error(f"Error generating question paper: {e}")

        # ----------------- Tab 4: Translation -----------------
        with tab4:
            st.subheader("🌐 Text Translation")
            st.markdown("Translate any text between multiple languages using the LLM.")
            
            # Input text area
            text_to_translate = st.text_area(
                "Enter text to translate:",
                height=150,
                placeholder="Enter the text you want to translate..."
            )
            
            # Language selection
            col1, col2 = st.columns(2)
            with col1:
                source_lang = st.selectbox(
                    "From Language",
                    ["English", "Hindi", "Kannada", "Telugu", "Marathi", "Tamil", "Bengali", "Gujarati", "Punjabi", "Malayalam", "Auto-detect"],
                    index=0,
                    key="translate_source"
                )
            
            with col2:
                target_lang = st.selectbox(
                    "To Language",
                    ["Hindi", "Kannada", "Telugu", "Marathi", "Tamil", "Bengali", "Gujarati", "Punjabi", "Malayalam", "English"],
                    index=0,
                    key="translate_target"
                )
            
            if st.button("Translate Text"):
                if not text_to_translate.strip():
                    st.warning("Please enter text to translate.")
                else:
                    with st.spinner("Translating..."):
                        try:
                            translated_text = translate_text(
                                llm, 
                                text_to_translate, 
                                source_lang if source_lang != "Auto-detect" else "auto-detected language", 
                                target_lang
                            )
                            st.markdown("### Translation Result")
                            st.write(translated_text)
                        except Exception as e:
                            st.error(f"Error during translation: {e}")
            
            # Quick translation shortcuts
            st.markdown("---")
            st.markdown("#### Quick Translation Shortcuts")
            
            if "current_summary" in st.session_state and st.session_state["current_summary"]:
                if st.button("📄 Translate Current Summary"):
                    with st.spinner("Translating summary..."):
                        try:
                            translated_summary = translate_text(
                                llm, 
                                st.session_state["current_summary"], 
                                "English", 
                                "Hindi"  # Default to Hindi
                            )
                            st.markdown("### Translated Summary (Hindi)")
                            st.write(translated_summary)
                        except Exception as e:
                            st.error(f"Error during translation: {e}")

    else:
        st.info("➡️ Upload a document, initialize LLM in the sidebar, and click **Extract & Index Document** to get started.")


if __name__ == "__main__":
    main()
