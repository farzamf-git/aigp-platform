"""Interface definitions, bindings, catalogs, compatibility, and projections."""

from aigp.shared.contracts.interfaces.bindings import BoundInterfaceContract
from aigp.shared.contracts.interfaces.catalog import ContractCatalog
from aigp.shared.contracts.interfaces.compatibility import compare_contracts
from aigp.shared.contracts.interfaces.definitions import (
    ErrorContract,
    IdempotencySemantics,
    InterfaceContract,
    InterfaceKind,
)

__all__ = [
    "BoundInterfaceContract",
    "ContractCatalog",
    "ErrorContract",
    "IdempotencySemantics",
    "InterfaceContract",
    "InterfaceKind",
    "compare_contracts",
]
