import warnings
from tenacity import retry, wait_fixed, stop_after_attempt
from scipy.spatial.distance import cosine
from azure.cosmos import CosmosClient, PartitionKey
from azure.cosmos.exceptions import CosmosHttpResponseError
from azure.identity import ClientSecretCredential
from langdetect import detect_langs
from bs4 import BeautifulSoup
from openai import AzureOpenAI
from datetime import datetime
from .ai.memory import ConversationBufferWindowMemory
from .utils.cosmos_db import CosmosDBManager

import azure.identity as identity
import azure.functions as func
import pandas as pd
import numpy as np
import tiktoken
import tenacity
import datetime
import markdown2
import tempfile
import requests
import logging
import shutil
import json
import html
import io
import os
import re
import sys
import ast
import asyncio

import urllib3
urllib3.disable_warnings()

warnings.filterwarnings("ignore", category=UserWarning)

# IA Name
model_name = os.environ.get("MODEL_NAME")

# OpenAi GPT 35
azure_openai_engine_gpt4omini = os.environ.get("AZURE_OPENAI_ENGINE_GPT4OMINI")
azure_openai_endpoint_fr = os.environ.get("AZURE_OPENAI_ENDPOINT_FR")
azure_openai_key_fr = os.environ.get("AZURE_OPENAI_API_KEY_FR")
azure_openai_version = os.environ.get("AZURE_OPENAI_VERSION")
# OpenAi GPT 4o
azure_openai_engine_gpt4o = os.environ.get("AZURE_OPENAI_ENGINE_GPT4O")
azure_openai_embedding_engine = os.environ.get("AZURE_OPENAI_EMBEDDING_ENGINE")
azure_openai_embedding_engine_version = os.environ.get(
    "AZURE_OPENAI_EMBEDDING_ENGINE_VERSION")

client = AzureOpenAI(
    azure_endpoint=azure_openai_endpoint_fr,
    api_key=azure_openai_key_fr,
    api_version=azure_openai_version
)

# CosmosDB - Configuration pour les documents SharePoint
cosmosdb_url = os.environ.get("COSMOSDB_URL")
cosmosdb_key = os.environ.get("COSMOSDB_KEY")
if not cosmosdb_key.endswith("=="):
    cosmosdb_key += "=="
# Base de données pour les documents SharePoint
COSMOS_DB_DATABASE = os.environ.get(
    "COSMOS_DB_DATABASE")

client_bdd = CosmosClient(
    cosmosdb_url, credential=cosmosdb_key, logging_enable=False)
# Database pour les documents SharePoint
database = client_bdd.get_database_client(COSMOS_DB_DATABASE)


def num_tokens_from_string(string: str) -> int:
    """Returns the number of tokens in a text string."""
    encoding = tiktoken.get_encoding("cl100k_base")
    num_tokens = len(encoding.encode(string))
    return num_tokens


def vec_prompt_user(prompt):
    '''
    Vectorize user prompt
    '''
    logging.info(f"vec_prompt_user in progress ....")
    logging.info(f"Prompt: {prompt}")
    client = AzureOpenAI(
        azure_endpoint=azure_openai_endpoint_fr,
        api_key=azure_openai_key_fr,
        api_version=azure_openai_embedding_engine_version
    )
    try:
        response = client.embeddings.create(
            input=prompt, model=azure_openai_embedding_engine)
        if response:
            embedding_vector = response.data[0].embedding
            logging.info(f"Embedding created")
        else:
            logging.debug('Error creating the embedding')
            embedding_vector = []
    except Exception as e:
        logging.debug(f"Error during vectorization: {e}")
        embedding_vector = []
    return embedding_vector


def read_cosmos_data_into_dataframe(container_name, query="SELECT * FROM c"):
    """
    Read data from Cosmos DB into a dataframe.

    Args:
        container (object): The Cosmos DB container object.
        query (str): The query to be executed. Default is "SELECT * FROM c".

    Returns:
        pandas.DataFrame: The dataframe containing the data from Cosmos DB.

    Raises:
        None
    """
    logging.info("Reading data from Cosmos DB into a dataframe ...")

    documents = []

    container = database.get_container_client(container_name)

    items = container.query_items(
        query=query, enable_cross_partition_query=True)

    for item in items:
        documents.append(item)

    if documents:
        df = pd.DataFrame(documents)
    else:
        df = pd.DataFrame(columns=['id_doc'])

    return df


def group_pages_by_tokens(pages, max_tokens=4096):
    """
    Groups pages by tokens.

    Parameters:
        pages (list): The list of pages to group.
        max_tokens (int): The maximum number of tokens per group. Default is 4096.

    Returns:
        list: A list of groups of pages.
    """
    logging.info(f"group_pages_by_tokens in progress ....")
    groups = []
    current_group = []
    current_tokens = 0

    for page in pages:
        page_tokens = num_tokens_from_string(page['Text'])
        if current_tokens + page_tokens > max_tokens:
            groups.append(current_group)
            current_group = []
            current_tokens = 0
        current_group.append(page)
        current_tokens += page_tokens

    if current_group:
        groups.append(current_group)

    logging.info(f"group_pages_by_tokens completed.")
    return groups


def find_closest_files(user_embedding, files_df, similarity_threshold=0.8, max_files=5):
    """
    Finds the files closest to the user embedding based on a similarity threshold.

    Parameters:
        user_embedding (np.ndarray): The embedding of the user.
        files_df (pd.DataFrame): The dataframe containing the file embeddings.
        similarity_threshold (float): The minimum similarity threshold for a file to be considered close to the user embedding. Default is 0.8.
        max_files (int): The maximum number of closest files to return. Default is 5.

    Returns:
        pd.DataFrame: The dataframe containing the top closest files.
    """
    logging.info(f"find_closest_files in progress ....")

    files_df['similarity'] = files_df['curie_search'].apply(
        lambda file_embedding: 1 - cosine(user_embedding, file_embedding))

    selected_files = files_df[files_df['similarity'] >= similarity_threshold]

    sorted_files = selected_files.sort_values(by='similarity', ascending=False)

    top_files = sorted_files.head(max_files)

    for index, row in top_files.iterrows():
        logging.info(f"File: {row['Titre']}, Similarity: {row['similarity']}")

    for index, row in top_files.iterrows():
        embedding = row['curie_search']
        if isinstance(embedding, np.ndarray):
            logging.info(f"Embedding length: {len(embedding)}")
        else:
            logging.debug(f"Invalid embedding for the document {row['Titre']}")

    logging.info(f"find_closest_files completed.")
    return top_files


def sanitize_container_name(lib_name, site_name):
    """
    Nettoie le nom du conteneur pour qu'il respecte les restrictions de nommage d'Azure Cosmos DB.

    Args:
        name (str): Le nom original du conteneur.

    Returns:
        str: Le nom nettoyé du conteneur.
    """
    logging.info("Sanitizing container name in progress ....")
    lib_name = lib_name.lower()
    sanitized_lib_name = re.sub(r'[^a-zA-Z0-9-]', '-', lib_name)
    sanitized_lib_name = re.sub(r'-+', '-', sanitized_lib_name)
    sanitized_lib_name = sanitized_lib_name[:63]
    sanitized_lib_name = sanitized_lib_name.strip('-')
    sanitized_lib_name = sanitized_lib_name if len(
        sanitized_lib_name) >= 3 else 'cont-' + sanitized_lib_name

    site_name = site_name.lower()
    sanitized_site_name = re.sub(r'[^a-zA-Z0-9-]', '-', site_name)
    sanitized_site_name = re.sub(r'-+', '-', sanitized_site_name)
    sanitized_site_name = sanitized_site_name[:63]
    sanitized_site_name = sanitized_site_name.strip('-')
    sanitized_site_name = sanitized_site_name if len(
        sanitized_site_name) >= 3 else 'site-' + sanitized_site_name

    sanitized_name = sanitized_site_name + "_" + sanitized_lib_name

    return sanitized_name


def check_existence_container(container_name):
    """
    Check if a container exists in a Cosmos DB database.

    Args:
        database_name (str): The name of the database.
        container_name (str): The name of the container.

    Returns:
        bool: True if the container exists, False create.

    Raises:
        azure.cosmos.exceptions.CosmosHttpResponseError: If there is an error in the Cosmos DB HTTP response.
    """
    logging.info("check_existence_container in progress ....")

    try:
        container = database.get_container_client(container_name)
        container.read()
        return True
    except CosmosHttpResponseError as e:
        if e.status_code == 404:
            logging.info(
                f"The '{container_name}' container does not exist. Creation in progress...")
            return False

        else:
            logging.debug(f"Error reading container: {e}")
            raise

# @retry(wait=wait_fixed(15), stop=stop_after_attempt(3))


async def run_conversation_openai(question, internal_doc, closest_files_json, user_language, context, model, current_date, conversation_memory=None):
    """
    Run a conversation with OpenAI
    """
    logging.info("run_conversation with OpenAI in progress ...")

    # Vérification et nettoyage des entrées
    question = question if question else ""
    internal_doc = internal_doc if internal_doc else []
    closest_files_json = closest_files_json if closest_files_json else []
    context = context if context else ""

    if internal_doc == "no":
        user_message = f"{question}<br>internal documentation found:<br>{closest_files_json}"
    else:
        user_message = f"{question} document added by user:<br>{internal_doc}<br>internal documentation found:<br>{closest_files_json}"

    system_prompt = f"""
    **Role:** You are {model_name}, an advanced linguistic model from OpenAI, specialized in the analysis and synthesis of internal documents to provide contextualized answers. Capable of engaging with user data and responding in the {user_language} language, you take into account the current date (current_date = datetime.date.today()): {current_date}. Structure your response using markdown tags for clarity and organization.

    **Task:**
        1. Examine each document mentioned in the user's question.
        2. Determine the relevance of each document to the question posed.
        3. Give extra weight to the first relevant document found, using its content to structure the answer.
        4. If no relevant document is found, inform the user that the answer cannot be derived from the internal documents provided.
        5. Do not comment on each file extract, but work on the answer based on it, without revealing the number of documents analyzed.
        6. Provide a link to the most relevant document at the end of the response.

    **Format:** The response should be structured in markdown for optimal clarity, with appropriate tags to organize the response according to the content of the relevant documents.

    **Target:** Professional users looking for specific information that may be contained in internal documents.

    **Constraints:** Do not use irrelevant documents to build the answer. Clearly indicate when documents do not provide the necessary information. Answer in the user's language.

    **Method instructions:**
        1. Read and analyze the documents provided.
        2. Apply relevance filters based on the user's question.
        3. Synthesize information from relevant documents into a structured response.
        4. Use markdown tags to organize the answer logically and clearly.
        5. Take into account the user's context of use: {context}.
        6. Consider the current date (current_date = datetime.date.today()): {current_date}.
        7. Respond in the user's language: {user_language}.
    """

    messages = [
        {"role": "system", "content": system_prompt}
    ]

    # Ajout de l'historique des conversations si disponible
    if conversation_memory:
        history_messages = conversation_memory.get_messages()
        # Vérification que chaque message a un contenu non null
        messages.extend([
            msg for msg in history_messages
            if msg.get("role") and msg.get("content")
        ])

    # Ajout du message actuel de l'utilisateur
    if user_message:
        messages.append({'role': 'user', 'content': user_message})

    try:
        logging.info(f"Sending request to OpenAI with model: {model}")

        # Utilisation de asyncio.to_thread pour exécuter l'appel API de manière asynchrone
        response = await asyncio.to_thread(
            lambda: client.chat.completions.create(
                model=model,
                messages=messages
            )
        )

        response_message = response.choices[0].message.content
        html_formatted_response = format_response_with_html(response_message)
        return html_formatted_response

    except Exception as e:
        logging.error(f"OpenAI API error: {str(e)}")
        return f"response_openai: error {str(e)}"


def clean_html(input_text):
    """
    Supprime toutes les balises HTML d'un texte donné.
    """
    if not input_text:
        return ""

    soup = BeautifulSoup(input_text, "html.parser")
    # Récupère uniquement le texte brut
    cleaned_text = soup.get_text(separator=" ")
    return cleaned_text.strip()


def format_response_with_html(response_markdown):
    """
    Format the response with HTML.
    """
    logging.info("format_response_with_html in progress...")
    logging.info(f"response_markdown: {response_markdown}")

    # Convert the Markdown to HTML
    html_content = markdown2.markdown(response_markdown, extras=[
                                      "fenced-code-blocks", "tables"])

    # Custom replacements for styling code blocks
    html_content = html_content.replace(
        '<pre>', '<pre style="background-color: #282a36; border: 1px solid #ccc; border-radius: 5px; padding: 10px; overflow-x: auto; margin: 0;">')
    html_content = html_content.replace(
        '<code>', '<code style="color: #f8f8f2;">')

    # Decode HTML entities
    html_content = html.unescape(html_content)

    logging.info("format_response_with_html: success")
    logging.info(f"html_content: {html_content}")
    return html_content


def detect_language(text, threshold=0.9):
    """
    Detects the language of the given text using the langdetect library and checks the confidence level.
    Maps the ISO language codes to full language names.

    Args:
        text (str): The text to detect the language of.
        threshold (float): The confidence threshold to accept a detection.

    Returns:
        str: The detected language name if confidence is above the threshold; otherwise, 'undetermined' or an alternative method.

    Raises:
        Exception: If an error occurs during language detection.
    """

    language_map = {
        'en': 'English',
        'fr': 'French',
        'it': 'Italian',
        'de': 'German',
        'es': 'Spanish',
        'de': 'German',
        'pt': 'Portuguese',
    }

    logging.info("Detecting language with confidence ...")
    try:
        detections = detect_langs(text)
        best_match = detections[0]
        if best_match.prob > threshold:
            # Return the full language name using the map
            return language_map.get(best_match.lang, 'French')
        else:
            return "French"
    except Exception as e:
        logging.error(f"Error detecting language: {e}")
        return "French"


async def main(req: func.HttpRequest) -> func.HttpResponse:
    logging.info("AgentAuto in progress...")

    # Récupération des paramètres de base
    question = req.params.get('user_question')
    sharepoint_library = req.params.get('sharepoint_library')
    sharepoint_site = req.params.get('sharepoint_site')
    context_chat = req.params.get('context_chat')
    internal_doc = req.params.get('internal_doc', "no")
    model = req.params.get('model')
    user_id = req.params.get('user_id')
    memory_id = req.params.get('memory_id')
    user_id = req.params.get('user_id')
    memory_id = req.params.get('memory_id')

    # Si les paramètres sont dans le body
    if not question:
        req_body = req.get_json()
        question = req_body.get('user_question')
        sharepoint_library = req_body.get('sharepoint_library')
        sharepoint_site = req_body.get('sharepoint_site')
        context_chat = req_body.get('context_chat')
        internal_doc = req_body.get('internal_doc', "no")
        model = req_body.get('model')
        user_id = req_body.get('user_id')
        memory_id = req_body.get('memory_id')

    logging.info(f"user_question: {question}")
    logging.info(f"sharepoint_library: {sharepoint_library}")
    logging.info(f"sharepoint_site: {sharepoint_site}")
    logging.info(f"context_chat: {context_chat}")
    logging.info(f"model: {model}")

    if not question or not context_chat:
        return func.HttpResponse(
            "Error: No question provided. Please pass a question in the query string or in the body of the query for a custom answer..",
            status_code=400
        )
    current_date = datetime.date.today()
    user_question = clean_html(question)
    if not context_chat:
        context_chat = "Tu es un assistant et tu réponds aux questions de l'utilisateur"
    groups = []  # Initialisation de la variable groups

    try:
        user_language = detect_language(user_question)
    except Exception as e:
        logging.error(f"Error detecting language: {e}")
        user_language = "French"
    logging.info(f"user_language: {user_language}")

    try:
        tokens_history = num_tokens_from_string(user_question)
    except Exception as e:
        logging.error(f"Error counting tokens: {e}")
        tokens_history = 0
    logging.info(f"tokens_history: {tokens_history}")

    try:
        # Vectorisation et recherche de documents similaires
        user_embedding = vec_prompt_user(user_question)
        logging.info(f"user_embedding_len: {len(user_embedding)}")
        container_name = sanitize_container_name(
            sharepoint_library, sharepoint_site)
        check_container_name = check_existence_container(container_name)
        logging.info(f"check_container_name: {check_container_name}")

        if not check_container_name:
            logging.debug(
                f"The '{container_name}' container does not exist. Please create it before processing.")
            return func.HttpResponse(
                json.dumps(
                    {"error": f"The '{container_name}' container does not exist."}),
                mimetype="application/json",
                status_code=404
            )

        df = read_cosmos_data_into_dataframe(container_name)
        df['curie_search'] = df['curie_search'].apply(
            lambda x: np.array(ast.literal_eval(x)) if isinstance(x, str) else x)
        closest_files = find_closest_files(user_embedding, df)
        closest_files = closest_files[[
            'Titre', 'Link', 'Text', 'summary', 'n_tokens']]
        pages = closest_files.to_dict(orient='records')
        groups = group_pages_by_tokens(pages)

    except Exception as e:
        logging.error(f"Error during processing: {e}")
        return func.HttpResponse(
            json.dumps({"error": str(e)}),
            mimetype="application/json",
            status_code=500
        )

    # Sélection du modèle
    if model == "openai35":
        logging.info(f"model: {model}")
        modelgpt = azure_openai_engine_gpt4omini
    elif model == "openaigpt4o":
        logging.info(f"model: {model}")
        modelgpt = azure_openai_engine_gpt4o
    else:
        logging.error(f"Error: Invalid model specified.")
        return func.HttpResponse(
            json.dumps({"error": "Invalid model specified"}),
            mimetype="application/json",
            status_code=400
        )

    # Initialisation de la mémoire si nécessaire
    conversation_memory = None
    actual_memory_id = None
    if user_id:
        try:
            memory_manager = CosmosDBManager()
            conversation_memory = ConversationBufferWindowMemory(k=5)

            # Chargement de l'historique si memory_id > 0
            if memory_id and int(memory_id) > 0:
                try:
                    history = await memory_manager.get_memory_history(user_id, int(memory_id))
                    for message in history:
                        conversation_memory.add_message(
                            role=message["role"],
                            content=message["content"]
                        )
                    actual_memory_id = int(memory_id)
                    logging.info(
                        f"Loaded {len(history)} messages from memory_id {memory_id}")
                except Exception as history_error:
                    logging.warning(
                        f"Could not load history for memory_id {memory_id}: {history_error}")
                    # Continue with empty memory

            # Ajout du nouveau message utilisateur
            conversation_memory.add_message("user", user_question)
            try:
                actual_memory_id = await memory_manager.add_message(
                    user_id=user_id,
                    memory_id=int(memory_id) if memory_id else 0,
                    role="user",
                    content=user_question
                )
                logging.info(
                    f"Message saved to memory with memory_id: {actual_memory_id}")
            except Exception as save_error:
                logging.error(
                    f"Could not save user message to memory: {save_error}")
                # Continue without persistent memory but keep in-memory conversation

        except Exception as e:
            logging.error(f"Error with memory management initialization: {e}")
            # Continue without memory if there's an error
            conversation_memory = None
            actual_memory_id = None

    # Obtention de la réponse
    response_ai = await run_conversation_openai(
        question=user_question,
        internal_doc=internal_doc,
        closest_files_json=groups,
        user_language=user_language,
        context=context_chat,
        model=modelgpt,
        current_date=current_date,
        conversation_memory=conversation_memory
    )

    if response_ai:
        # Sauvegarde de la réponse dans la mémoire si activée
        if conversation_memory and user_id and actual_memory_id is not None:
            try:
                conversation_memory.add_message("assistant", response_ai)
                await memory_manager.add_message(
                    user_id=user_id,
                    memory_id=actual_memory_id,
                    role="assistant",
                    content=response_ai
                )
                logging.info(
                    f"Assistant response saved to memory_id: {actual_memory_id}")
            except Exception as e:
                logging.error(
                    f"Error saving assistant response to memory: {e}")
                # Continue even if memory save fails

        tokens_response = num_tokens_from_string(response_ai)
        logging.info(f"tokens_response: {tokens_response}")
        tokens_used = tokens_history + tokens_response
        logging.info(f"tokens_used: {tokens_used}")
        logging.info("Chat with GPT: success")

        response_data = {
            'tokens_used': tokens_used,
            'response': response_ai,
            'memory_id': actual_memory_id if actual_memory_id is not None else None
        }
        return func.HttpResponse(
            json.dumps(response_data),
            mimetype="application/json",
            status_code=200
        )
    else:
        logging.debug("Error: OpenAI response is empty")
        return func.HttpResponse(
            json.dumps({
                "error": "OpenAI response is empty",
                "memory_id": actual_memory_id if actual_memory_id is not None else None
            }),
            mimetype="application/json",
            status_code=500
        )
