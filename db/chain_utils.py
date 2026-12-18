from __future__ import annotations

import re

EVM_CHAIN_IDS = frozenset({"1", "56", "8453", "42161", "59144", "146"})
SOLANA_CHAIN_ID = "CT_501"

MANUAL_CHAIN_OPTIONS: dict[str, str] = {
    "56": "BSC (56)",
    "1": "Ethereum (1)",
    "8453": "Base (8453)",
    SOLANA_CHAIN_ID: "Solana (CT_501)",
}

EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
SOLANA_ADDRESS_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def is_evm_chain(chain_id: str) -> bool:
    return str(chain_id) in EVM_CHAIN_IDS


def normalize_contract_address(chain_id: str, contract_address: str) -> str:
    raw = (contract_address or "").strip()
    if is_evm_chain(chain_id):
        return raw.lower()
    if str(chain_id) == SOLANA_CHAIN_ID:
        return raw
    if raw.startswith("0x"):
        return raw.lower()
    return raw


def validate_contract_address(chain_id: str, contract_address: str) -> None:
    raw = (contract_address or "").strip()
    if not raw:
        raise ValueError("合约地址不能为空")
    if is_evm_chain(chain_id):
        if not EVM_ADDRESS_RE.match(raw):
            raise ValueError("EVM 合约地址格式无效（需 0x 开头 42 位十六进制）")
        return
    if str(chain_id) == SOLANA_CHAIN_ID:
        if not SOLANA_ADDRESS_RE.match(raw):
            raise ValueError("Solana mint 地址格式无效")
        return
    if raw.startswith("0x"):
        if not EVM_ADDRESS_RE.match(raw):
            raise ValueError("合约地址格式无效")
        return
    if len(raw) < 8:
        raise ValueError("合约地址格式无效")


def contract_input_placeholder(chain_id: str) -> str:
    if str(chain_id) == SOLANA_CHAIN_ID:
        return "Solana mint 地址，如 dfh5dzrg..."
    return "0x..."
