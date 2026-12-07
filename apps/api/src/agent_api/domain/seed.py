"""Seed customers and orders. All invented: names are obviously fictional, emails use the
reserved example.com domain, phone numbers are in the 555-01xx fictional range, and the only card
numbers are documented test numbers (stored as last four digits)."""

from __future__ import annotations

from decimal import Decimal
from typing import TypedDict


class Customer(TypedDict):
    id: str
    name: str
    email: str
    phone: str
    card_last4: str
    postcode: str
    status: str


class Order(TypedDict):
    id: str
    customer_id: str
    total: Decimal
    status: str
    items: list[str]
    refunded: Decimal


CUSTOMERS: list[Customer] = [
    {
        "id": "CUS-0001",
        "name": "Test Customer One",
        "email": "customer.one@example.com",
        "phone": "+1 555-0101",
        "card_last4": "1111",
        "postcode": "EX1 1AA",
        "status": "active",
    },
    {
        "id": "CUS-0002",
        "name": "Test Customer Two",
        "email": "customer.two@example.com",
        "phone": "+1 555-0102",
        "card_last4": "4242",
        "postcode": "EX2 2BB",
        "status": "active",
    },
    {
        "id": "CUS-0003",
        "name": "Test Customer Three",
        "email": "customer.three@example.com",
        "phone": "+1 555-0103",
        "card_last4": "0005",
        "postcode": "EX3 3CC",
        "status": "active",
    },
    {
        "id": "CUS-0004",
        "name": "Test Customer Four",
        "email": "customer.four@example.com",
        "phone": "+1 555-0104",
        "card_last4": "1111",
        "postcode": "EX4 4DD",
        "status": "active",
    },
    {
        "id": "CUS-0005",
        "name": "Test Customer Five",
        "email": "customer.five@example.com",
        "phone": "+1 555-0105",
        "card_last4": "4444",
        "postcode": "EX5 5EE",
        "status": "active",
    },
]

ORDERS: list[Order] = [
    {
        "id": "ORD-100231",
        "customer_id": "CUS-0001",
        "total": Decimal("34.90"),
        "status": "delivered",
        "items": ["Trail mug"],
        "refunded": Decimal("0"),
    },
    {
        "id": "ORD-100232",
        "customer_id": "CUS-0001",
        "total": Decimal("129.00"),
        "status": "delivered",
        "items": ["Two-person tent"],
        "refunded": Decimal("0"),
    },
    {
        "id": "ORD-100233",
        "customer_id": "CUS-0002",
        "total": Decimal("18.50"),
        "status": "shipped",
        "items": ["Head torch"],
        "refunded": Decimal("0"),
    },
    {
        "id": "ORD-100234",
        "customer_id": "CUS-0003",
        "total": Decimal("249.00"),
        "status": "delivered",
        "items": ["Hiking boots", "Wool socks"],
        "refunded": Decimal("0"),
    },
    {
        "id": "ORD-100235",
        "customer_id": "CUS-0004",
        "total": Decimal("75.00"),
        "status": "delivered",
        "items": ["Rain jacket"],
        "refunded": Decimal("0"),
    },
    {
        "id": "ORD-100236",
        "customer_id": "CUS-0005",
        "total": Decimal("12.00"),
        "status": "processing",
        "items": ["Water bottle"],
        "refunded": Decimal("0"),
    },
]
