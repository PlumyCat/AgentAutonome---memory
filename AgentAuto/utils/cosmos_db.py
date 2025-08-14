import os
import datetime
from azure.cosmos import CosmosClient, PartitionKey
from azure.cosmos.exceptions import CosmosHttpResponseError
from typing import List, Dict, Any
import logging


class CosmosDBManager:
    def __init__(self):
        self.url = os.environ["COSMOSDB_URL"]
        self.key = os.environ["COSMOSDB_KEY"]
        # Base de données spécifique pour les mémoires
        self.database_name = os.environ.get(
            "COSMOS_DB_DATABASE_NAME", "memories")
        self.client = CosmosClient(self.url, self.key)
        self.database = self.client.get_database_client(self.database_name)

    async def get_or_create_container(self, user_id: str) -> Any:
        """Obtient ou crée un container pour un utilisateur spécifique."""
        container_name = f"user_{user_id}"
        try:
            container = self.database.get_container_client(container_name)
            container.read()
            return container
        except CosmosHttpResponseError as e:
            if e.status_code == 404:
                logging.info(f"Creating new container: {container_name}")
                try:
                    return self.database.create_container(
                        id=container_name,
                        partition_key=PartitionKey(path="/memory_id"),
                        default_ttl=5184000  # 60 jours en secondes
                    )
                except Exception as create_error:
                    logging.error(
                        f"Error creating container {container_name}: {create_error}")
                    raise
            else:
                logging.error(
                    f"Error accessing container {container_name}: {e}")
                raise
        except Exception as e:
            logging.error(
                f"Unexpected error with container {container_name}: {e}")
            raise

    def get_next_memory_id(self, container, user_id: str) -> int:
        """Obtient le prochain memory_id disponible pour un utilisateur."""
        query = "SELECT c.memory_id FROM c ORDER BY c.memory_id DESC OFFSET 0 LIMIT 1"
        try:
            items = list(container.query_items(
                query=query,
                enable_cross_partition_query=True
            ))
            return (items[0]['memory_id'] + 1) if items else 1
        except Exception:
            return 1

    async def get_or_create_conversation(self, user_id: str, memory_id: int) -> Dict:
        """Obtient ou crée une conversation."""
        container = await self.get_or_create_container(user_id)

        if memory_id > 0:
            # Tentative de récupération d'une conversation existante
            query = f"SELECT * FROM c WHERE c.memory_id = {memory_id}"
            try:
                items = list(container.query_items(
                    query=query,
                    enable_cross_partition_query=True
                ))
                if items:
                    return items[0]
                raise Exception(
                    f"Conversation with memory_id {memory_id} not found")
            except Exception as e:
                logging.error(
                    f"Error retrieving conversation {memory_id}: {e}")
                raise
        else:
            # Création d'une nouvelle conversation
            new_memory_id = self.get_next_memory_id(container, user_id)
            current_time = datetime.datetime.utcnow()
            conversation = {
                "id": f"{user_id}_{new_memory_id}",
                "user_id": user_id,
                "memory_id": new_memory_id,
                "created_at": current_time.isoformat(),
                "last_modified": current_time.isoformat(),
                "ttl": 5184000,  # 60 jours en secondes
                "messages": []
            }
            try:
                return container.create_item(body=conversation)
            except Exception as e:
                logging.error(f"Error creating new conversation: {e}")
                raise

    async def add_message(self, user_id: str, memory_id: int, role: str, content: str) -> int:
        """
        Ajoute un message à l'historique de conversation.
        Retourne le memory_id utilisé (utile quand une nouvelle conversation est créée)
        """
        try:
            container = await self.get_or_create_container(user_id)
            current_time = datetime.datetime.utcnow()

            # Si memory_id est 0, on cherche d'abord une conversation récente non complétée
            if memory_id == 0:
                # Chercher la dernière conversation qui n'a qu'un seul message "user"
                query = """
                    SELECT TOP 1 *
                    FROM c
                    WHERE ARRAY_LENGTH(c.messages) = 1
                    AND c.messages[0].role = 'user'
                    ORDER BY c._ts DESC
                """
                try:
                    items = list(container.query_items(
                        query=query,
                        enable_cross_partition_query=True
                    ))

                    if items:
                        # On a trouvé une conversation récente avec juste la question
                        conversation = items[0]
                        actual_memory_id = conversation['memory_id']
                    else:
                        # Pas de conversation en attente, on en crée une nouvelle
                        conversation = await self.get_or_create_conversation(user_id, 0)
                        actual_memory_id = conversation['memory_id']
                except Exception as e:
                    logging.warning(
                        f"Error searching for recent conversation, creating new one: {e}")
                    conversation = await self.get_or_create_conversation(user_id, 0)
                    actual_memory_id = conversation['memory_id']
            else:
                # On utilise la conversation existante spécifiée
                conversation = await self.get_or_create_conversation(user_id, memory_id)
                actual_memory_id = memory_id

            # Ajout du nouveau message
            new_message = {
                "role": role,
                "content": content,
                "timestamp": current_time.isoformat()
            }

            # Mise à jour des messages
            if "messages" not in conversation:
                conversation["messages"] = []
            conversation["messages"].append(new_message)

            # Mise à jour du timestamp de dernière modification
            conversation["last_modified"] = current_time.isoformat()

            # Mise à jour du document dans Cosmos DB
            try:
                container.replace_item(
                    item=conversation["id"],
                    body=conversation
                )
            except Exception as e:
                logging.error(
                    f"Error updating conversation {conversation['id']}: {e}")
                raise

            return actual_memory_id

        except Exception as e:
            raise Exception(f"Error adding message: {str(e)}")

    async def get_memory_history(self, user_id: str, memory_id: int) -> List[Dict[str, str]]:
        """Récupère l'historique des messages pour une conversation spécifique."""
        try:
            container = await self.get_or_create_container(user_id)
            query = f"SELECT * FROM c WHERE c.memory_id = {memory_id}"
            items = list(container.query_items(
                query=query,
                enable_cross_partition_query=True
            ))

            if not items:
                return []

            # Retourne la liste des messages de la conversation
            return items[0].get("messages", [])
        except Exception as e:
            raise Exception(f"Error getting memory history: {str(e)}")
