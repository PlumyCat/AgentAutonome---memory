from typing import List, Dict, Optional
from collections import deque

class ConversationMemory:
    def __init__(self, max_tokens: int = 81920):
        self.messages = []
        self.max_tokens = max_tokens

    def add_message(self, role: str, content: str) -> None:
        """Ajoute un message à la mémoire."""
        self.messages.append({"role": role, "content": content})
        self._truncate_if_needed()

    def get_messages(self) -> List[Dict[str, str]]:
        """Récupère tous les messages en mémoire."""
        return self.messages

    def clear(self) -> None:
        """Efface la mémoire."""
        self.messages = []

    def _truncate_if_needed(self) -> None:
        """Tronque la mémoire si elle dépasse la limite de tokens."""
        total_tokens = sum(len(msg["content"]) for msg in self.messages)
        while total_tokens > self.max_tokens and self.messages:
            removed_msg = self.messages.pop(0)
            total_tokens -= len(removed_msg["content"])

class ConversationBufferWindowMemory(ConversationMemory):
    def __init__(self, k: int = 5, max_tokens: int = 81920):
        super().__init__(max_tokens)
        self.k = k
        self.messages = deque(maxlen=k)

    def add_message(self, role: str, content: str) -> None:
        """Ajoute un message à la fenêtre glissante."""
        self.messages.append({"role": role, "content": content})

    def get_messages(self) -> List[Dict[str, str]]:
        """Récupère les k derniers messages."""
        return list(self.messages) 