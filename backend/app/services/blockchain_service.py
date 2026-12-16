from collections.abc import Callable
from pathlib import Path
from threading import RLock

from app.blockchain.block import Block
from app.blockchain.chain import Blockchain
from app.blockchain.storage import load_chain, save_chain
from app.blockchain.transaction import DealStatus, StatusChange, hash_file


class BlockchainService:
    def __init__(self, path: Path):
        self.path = path
        self._lock = RLock()
        self.chain: Blockchain = load_chain(path)
        self._demo_backup: dict | None = None
        self.on_new_block: Callable[[Block], None] | None = None
        self.consensus = None

    def record(
        self, deal_id: str, status: int, file_path: str | None = None
    ) -> tuple[str, int]:
        """Добавить запись о смене статуса (опционально - с привязкой внешнего файла).

        Raises:
            ValueError: недопустимый статус.
            FileNotFoundError: указанный файл не существует.
        """
        if self.consensus is not None:
            raise RuntimeError(
                "Прямое создание блоков отключено: используйте submit_record() "
                "для прохождения консенсуса"
            )
        with self._lock:
            file_hash = None
            if file_path is not None:
                if not Path(file_path).is_file():
                    raise FileNotFoundError(file_path)
                file_hash = hash_file(file_path)
            tx = StatusChange(
                deal_id=deal_id, status=status, file_path=file_path, file_hash=file_hash
            )
            block = self.chain.add_block([tx])
            try:
                self.persist()
            except OSError:
                self.chain.chain.pop()
                raise
        self._emit_new_block(block)
        return block.hash, block.index

    def submit_record(
        self, deal_id: str, status: int, file_path: str | None = None
    ) -> dict:
        """Запись только через механизм консенсуса.

        Возвращает tx_hash/block_index только для подтверждённого блока;
        для pending-записи они None, а outcome/pending сообщают состояние.
        """
        consensus = self.consensus
        if consensus is None:
            raise RuntimeError(
                "Консенсус не подключён: запись не может быть добавлена в блокчейн"
            )
        receipt = consensus.submit_record(
            {"deal_id": deal_id, "status": status, "file_path": file_path}
        )
        source = receipt
        if receipt.get("forwarded"):
            source = receipt.get("leader_receipt") or {}
        proposal = source.get("proposal") or {}
        inner = proposal.get("proposal") or {}
        outcome = proposal.get("outcome")
        committed = outcome == "committed"
        return {
            "accepted": receipt.get("accepted", True),
            "record_id": receipt.get("record_id"),
            "tx_hash": inner.get("block_hash") if committed else None,
            "block_index": inner.get("index") if committed else None,
            "pending": not committed,
            "outcome": outcome,
            "forwarded": receipt.get("forwarded", False),
            "proposal_error": source.get("proposal_error"),
        }

    def _emit_new_block(self, block: Block) -> None:
        callback = self.on_new_block
        if callback is None:
            return
        try:
            callback(block)
        except Exception:
            pass

    def persist(self) -> None:
        with self._lock:
            save_chain(self.chain, self.path)

    def accept_peer_block(self, block: Block, *, consensus_verified: bool = False) -> None:
        if self.consensus is not None and not consensus_verified:
            raise PermissionError(
                "Отклонён блок без подтверждённого commit консенсуса"
            )
        with self._lock:
            self.chain.append_peer_block(block)
            try:
                self.persist()
            except OSError:
                self.chain.chain.pop()
                raise
        self._emit_new_block(block)

    def is_valid(self) -> bool:
        return self.chain.is_valid()

    def validate(self) -> dict:
        """Подробный отчёт о проверке: valid, первая точка разрыва и все ошибки."""
        errors = self.chain.validate()
        return {
            "valid": not errors,
            "first_break": errors[0].to_dict() if errors else None,
            "errors": [e.to_dict() for e in errors],
        }

    def verify_files(self) -> dict:
        """Сверка реальных файлов с хэшами, сохранёнными в записях."""
        errors = self.chain.verify_files()
        return {"valid": not errors, "errors": [e.to_dict() for e in errors]}

    def chain_dump(self) -> dict:
        return self.chain.to_dict()

    def deal_history(self, deal_id: str) -> list[dict]:
        return [tx.to_dict() for tx in self.chain.get_deal_history(deal_id)]

    @property
    def demo_tampered(self) -> bool:
        return self._demo_backup is not None

    # ---------- учебная порча цепочки (только в памяти, файл не меняется) ----------

    DEMO_MUTATIONS = {
        "tx_status",
        "tx_deal_id",
        "tx_content_hash",
        "block_hash",
        "previous_hash",
        "index",
    }

    def demo_tamper(self, block_index: int, mutation: str) -> dict:
        """Повредить блок в памяти, чтобы validate() показал ошибки.

        JSON-файл не перезаписывается: после перезапуска процесса цепочка
        снова целая. Снимок для отката хранится до demo_restore().
        """
        if mutation not in self.DEMO_MUTATIONS:
            raise ValueError(f"Неизвестная порча: {mutation}")
        if not 0 <= block_index < len(self.chain.chain):
            raise IndexError(f"Блок #{block_index} не существует")
        with self._lock:
            if self._demo_backup is None:
                self._demo_backup = self.chain.to_dict()
            block = self.chain.chain[block_index]
            if mutation == "tx_status":
                tx = block.transactions[0]
                tx.status = DealStatus((int(tx.status) + 1) % len(DealStatus))
            elif mutation == "tx_deal_id":
                block.transactions[0].deal_id += "-tampered"
            elif mutation == "tx_content_hash":
                block.transactions[0].content_hash = "0" * 64
            elif mutation == "block_hash":
                block.hash = "0" * 64
            elif mutation == "previous_hash":
                block.previous_hash = "0" * 64
            elif mutation == "index":
                block.index += 1
            return {
                "tampered": True,
                "mutation": mutation,
                "block_index": block_index,
                "report": self.validate(),
            }

    def demo_restore(self) -> dict:
        """Откатить порчу: восстановить цепочку из снимка (или перечитать файл)."""
        with self._lock:
            if self._demo_backup is not None:
                self.chain = Blockchain.from_dict(self._demo_backup)
                self._demo_backup = None
            else:
                self.chain = load_chain(self.path)
            return {"tampered": False, "report": self.validate()}

    def validate_status(self, status: int) -> DealStatus:
        return DealStatus(status)