"""Deterministic SQLite and PostgreSQL 9.3+ schemas for Apps A, B, and C.

All tables work on SQLite 3.x, PostgreSQL 9.3.6 (ChoreBoy production), and
PostgreSQL 18.x (isolated local password-authenticated verification).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Sequence, Tuple


# ---------------------------------------------------------------- App A: Invoices

APP_A_SQLITE_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE customers (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        phone TEXT,
        city TEXT,
        email TEXT UNIQUE,
        credit_limit NUMERIC(10, 2) NOT NULL DEFAULT 5000.00
    )
    """,
    """
    CREATE TABLE products (
        id INTEGER PRIMARY KEY,
        sku TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        unit_price NUMERIC(10, 2) NOT NULL
    )
    """,
    """
    CREATE TABLE invoices (
        id INTEGER PRIMARY KEY,
        invoice_no TEXT NOT NULL UNIQUE,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        invoice_date DATE NOT NULL,
        discount_pct NUMERIC(5, 2) NOT NULL DEFAULT 0.00,
        tax_rate NUMERIC(5, 2) NOT NULL DEFAULT 8.25,
        notes TEXT,
        total NUMERIC(12, 2) NOT NULL DEFAULT 0.00
    )
    """,
    """
    CREATE TABLE invoice_lines (
        id INTEGER PRIMARY KEY,
        invoice_id INTEGER NOT NULL REFERENCES invoices(id),
        line_no INTEGER NOT NULL,
        product_id INTEGER REFERENCES products(id),
        description TEXT NOT NULL,
        qty INTEGER NOT NULL,
        unit_price NUMERIC(10, 2) NOT NULL,
        UNIQUE (invoice_id, line_no)
    )
    """,
)

APP_A_PG_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE customers (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        phone TEXT,
        city TEXT,
        email TEXT UNIQUE,
        credit_limit NUMERIC(10, 2) NOT NULL DEFAULT 5000.00
    )
    """,
    """
    CREATE TABLE products (
        id SERIAL PRIMARY KEY,
        sku TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        unit_price NUMERIC(10, 2) NOT NULL
    )
    """,
    """
    CREATE TABLE invoices (
        id SERIAL PRIMARY KEY,
        invoice_no TEXT NOT NULL UNIQUE,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        invoice_date DATE NOT NULL,
        discount_pct NUMERIC(5, 2) NOT NULL DEFAULT 0.00,
        tax_rate NUMERIC(5, 2) NOT NULL DEFAULT 8.25,
        notes TEXT,
        total NUMERIC(12, 2) NOT NULL DEFAULT 0.00
    )
    """,
    """
    CREATE TABLE invoice_lines (
        id SERIAL PRIMARY KEY,
        invoice_id INTEGER NOT NULL REFERENCES invoices(id),
        line_no INTEGER NOT NULL,
        product_id INTEGER REFERENCES products(id),
        description TEXT NOT NULL,
        qty INTEGER NOT NULL,
        unit_price NUMERIC(10, 2) NOT NULL,
        UNIQUE (invoice_id, line_no)
    )
    """,
)


# --------------------------------------------------------------- App B: Inventory

APP_B_SQLITE_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE categories (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        aisle TEXT
    )
    """,
    """
    CREATE TABLE products (
        id INTEGER PRIMARY KEY,
        sku TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        category_id INTEGER NOT NULL REFERENCES categories(id),
        unit_cost NUMERIC(10, 4) NOT NULL,
        on_hand INTEGER NOT NULL DEFAULT 0,
        reorder_level INTEGER NOT NULL DEFAULT 10,
        notes TEXT
    )
    """,
    """
    CREATE TABLE stock_movements (
        id INTEGER PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id),
        moved_at TIMESTAMP NOT NULL,
        movement_type TEXT NOT NULL,
        qty_delta INTEGER NOT NULL,
        reference_no TEXT,
        notes TEXT
    )
    """,
)

APP_B_PG_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE categories (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        aisle TEXT
    )
    """,
    """
    CREATE TABLE products (
        id SERIAL PRIMARY KEY,
        sku TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        category_id INTEGER NOT NULL REFERENCES categories(id),
        unit_cost NUMERIC(10, 4) NOT NULL,
        on_hand INTEGER NOT NULL DEFAULT 0,
        reorder_level INTEGER NOT NULL DEFAULT 10,
        notes TEXT
    )
    """,
    """
    CREATE TABLE stock_movements (
        id SERIAL PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id),
        moved_at TIMESTAMP NOT NULL,
        movement_type TEXT NOT NULL,
        qty_delta INTEGER NOT NULL,
        reference_no TEXT,
        notes TEXT
    )
    """,
)


# ------------------------------------------------------------- App C: Work Orders

APP_C_SQLITE_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE products (
        id INTEGER PRIMARY KEY,
        part_code TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        std_hours NUMERIC(8, 2) NOT NULL DEFAULT 1.00
    )
    """,
    """
    CREATE TABLE materials (
        id INTEGER PRIMARY KEY,
        part_code TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        unit_cost NUMERIC(10, 4) NOT NULL,
        on_hand NUMERIC(10, 3) NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE bom_items (
        id INTEGER PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id),
        material_id INTEGER NOT NULL REFERENCES materials(id),
        qty_per_unit NUMERIC(10, 3) NOT NULL,
        UNIQUE (product_id, material_id)
    )
    """,
    """
    CREATE TABLE work_orders (
        id INTEGER PRIMARY KEY,
        wo_number TEXT NOT NULL UNIQUE,
        product_id INTEGER NOT NULL REFERENCES products(id),
        status TEXT NOT NULL DEFAULT 'Draft',
        order_qty INTEGER NOT NULL DEFAULT 1,
        scheduled_date DATE NOT NULL,
        notes TEXT
    )
    """,
    """
    CREATE TABLE work_order_materials (
        id INTEGER PRIMARY KEY,
        work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
        material_id INTEGER NOT NULL REFERENCES materials(id),
        required_qty NUMERIC(10, 3) NOT NULL,
        issued_qty NUMERIC(10, 3) NOT NULL DEFAULT 0,
        unit_cost NUMERIC(10, 4) NOT NULL
    )
    """,
)

APP_C_PG_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE products (
        id SERIAL PRIMARY KEY,
        part_code TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        std_hours NUMERIC(8, 2) NOT NULL DEFAULT 1.00
    )
    """,
    """
    CREATE TABLE materials (
        id SERIAL PRIMARY KEY,
        part_code TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        unit_cost NUMERIC(10, 4) NOT NULL,
        on_hand NUMERIC(10, 3) NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE bom_items (
        id SERIAL PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id),
        material_id INTEGER NOT NULL REFERENCES materials(id),
        qty_per_unit NUMERIC(10, 3) NOT NULL,
        UNIQUE (product_id, material_id)
    )
    """,
    """
    CREATE TABLE work_orders (
        id SERIAL PRIMARY KEY,
        wo_number TEXT NOT NULL UNIQUE,
        product_id INTEGER NOT NULL REFERENCES products(id),
        status TEXT NOT NULL DEFAULT 'Draft',
        order_qty INTEGER NOT NULL DEFAULT 1,
        scheduled_date DATE NOT NULL,
        notes TEXT
    )
    """,
    """
    CREATE TABLE work_order_materials (
        id SERIAL PRIMARY KEY,
        work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
        material_id INTEGER NOT NULL REFERENCES materials(id),
        required_qty NUMERIC(10, 3) NOT NULL,
        issued_qty NUMERIC(10, 3) NOT NULL DEFAULT 0,
        unit_cost NUMERIC(10, 4) NOT NULL
    )
    """,
)


def _fresh_sqlite(path: Path, statements: Sequence[str]) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys = ON")
    for sql in statements:
        conn.execute(sql)
    return conn


def seed_app_a_sqlite(path: Path) -> None:
    conn = _fresh_sqlite(path, APP_A_SQLITE_DDL)
    try:
        conn.executemany(
            "INSERT INTO customers (id, name, phone, city, email, credit_limit) VALUES (?, ?, ?, ?, ?, ?)",
            (
                (1, "Acme Fabrication", "555-0100", "Columbus", "ap@acmefab.example", "25000.00"),
                (2, "Northwind Metalworks", "555-0101", "Toledo", "orders@northwind.example", "15000.00"),
                (3, "Heartland Truss", "555-0102", "Dayton", "billing@heartland.example", "40000.00"),
            ),
        )
        conn.executemany(
            "INSERT INTO products (id, sku, name, unit_price) VALUES (?, ?, ?, ?)",
            (
                (1, "PNL-26G", "26ga Ribbed Roof Panel", "145.50"),
                (2, "TRM-RDG", "Ridge Cap 10ft", "38.75"),
                (3, "DR-OVH12", "12x12 Insulated Overhead Door", "1249.95"),
            ),
        )
        conn.executemany(
            "INSERT INTO invoices (id, invoice_no, customer_id, invoice_date, discount_pct, tax_rate, notes, total) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (1, "INV-1001", 1, "2026-11-15", "5.00", "8.25", "Deliver to Bay 2.\nCall dock 30m prior.", "1494.66"),
                (2, "INV-1002", 2, "2026-11-18", "0.00", "7.50", "Rush shop pickup.", "312.83"),
            ),
        )
        conn.executemany(
            "INSERT INTO invoice_lines (id, invoice_id, line_no, product_id, description, qty, unit_price) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                (1, 1, 1, 3, "12x12 Insulated Overhead Door", 1, "1249.95"),
                (2, 1, 2, 2, "Ridge Cap 10ft", 5, "38.75"),
                (3, 2, 1, 1, "26ga Ribbed Roof Panel", 2, "145.50"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def seed_app_b_sqlite(path: Path) -> None:
    conn = _fresh_sqlite(path, APP_B_SQLITE_DDL)
    try:
        conn.executemany(
            "INSERT INTO categories (id, name, aisle) VALUES (?, ?, ?)",
            (
                (1, "Fasteners", "A1"),
                (2, "Steel Coil", "B4"),
                (3, "Door Hardware", "C2"),
            ),
        )
        conn.executemany(
            "INSERT INTO products (id, sku, name, category_id, unit_cost, on_hand, reorder_level, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (1, "SCR-150", "1.5in Metal-to-Wood Screw", 1, "0.0425", 2500, 500, "250ct bags; check zinc coat."),
                (2, "COIL-26W", "26ga White Painted Coil (lb)", 2, "1.1875", 420, 150, "Mill cert required."),
                (3, "SPR-TORS", "Torsion Spring Pair 2in", 3, "68.5000", 14, 5, "Heavy cycle rated."),
            ),
        )
        conn.executemany(
            "INSERT INTO stock_movements (id, product_id, moved_at, movement_type, qty_delta, reference_no, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                (1, 1, "2026-11-10 08:15:00", "RECEIVE", 3000, "PO-881", "Initial pallet delivery"),
                (2, 1, "2026-11-12 14:30:00", "ADJUST", -500, "WO-501", "Issued to panel line"),
                (3, 2, "2026-11-14 09:00:00", "RECEIVE", 420, "PO-889", "Coil lot #44A"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def seed_app_c_sqlite(path: Path) -> None:
    conn = _fresh_sqlite(path, APP_C_SQLITE_DDL)
    try:
        conn.executemany(
            "INSERT INTO products (id, part_code, title, std_hours) VALUES (?, ?, ?, ?)",
            (
                (1, "ASM-TRUSS30", "30ft Clear-Span Steel Truss", "4.50"),
                (2, "ASM-GABLE24", "24ft Gable End Frame", "2.75"),
            ),
        )
        conn.executemany(
            "INSERT INTO materials (id, part_code, title, unit_cost, on_hand) VALUES (?, ?, ?, ?, ?)",
            (
                (1, "RAW-TUBE2X2", "2x2 14ga Square Tube (ft)", "2.8750", "1200.000"),
                (2, "RAW-PLATE38", "3/8in Gusset Plate (ea)", "4.1250", "350.000"),
                (3, "RAW-WIRE035", "ER70S-6 MIG Wire (lb)", "3.4500", "180.500"),
            ),
        )
        conn.executemany(
            "INSERT INTO bom_items (id, product_id, material_id, qty_per_unit) VALUES (?, ?, ?, ?)",
            (
                (1, 1, 1, "68.500"),
                (2, 1, 2, "12.000"),
                (3, 1, 3, "1.250"),
                (4, 2, 1, "42.000"),
                (5, 2, 2, "8.000"),
            ),
        )
        conn.executemany(
            "INSERT INTO work_orders (id, wo_number, product_id, status, order_qty, scheduled_date, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                (1, "WO-5001", 1, "Draft", 4, "2026-12-05", "Verify jig #2 alignment before weld."),
                (2, "WO-5002", 2, "Completed", 2, "2026-11-28", "Shipped on flatbed #4."),
            ),
        )
        conn.executemany(
            "INSERT INTO work_order_materials (id, work_order_id, material_id, required_qty, issued_qty, unit_cost) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                (1, 1, 1, "274.000", "100.000", "2.8750"),
                (2, 1, 2, "48.000", "48.000", "4.1250"),
                (3, 2, 1, "84.000", "84.000", "2.8750"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def seed_postgres(connection: object, ddl: Sequence[str], inserts: Sequence[Tuple[str, Sequence[Tuple[object, ...]]]]) -> None:
    """Create and seed a schema on PostgreSQL (9.3 or 18.x) using a DB-API connection."""
    cursor = connection.cursor()  # type: ignore[attr-defined]
    try:
        for sql in ddl:
            cursor.execute(sql)
        for stmt, rows in inserts:
            for row in rows:
                cursor.execute(stmt, row)
        connection.commit()  # type: ignore[attr-defined]
    finally:
        close = getattr(cursor, "close", None)
        if callable(close):
            close()


def seed_app_a_postgres(connection: object) -> None:
    seed_postgres(
        connection,
        APP_A_PG_DDL,
        (
            (
                "INSERT INTO customers (name, phone, city, email, credit_limit) VALUES (%s, %s, %s, %s, %s)",
                (
                    ("Acme Fabrication", "555-0100", "Columbus", "ap@acmefab.example", "25000.00"),
                    ("Northwind Metalworks", "555-0101", "Toledo", "orders@northwind.example", "15000.00"),
                    ("Heartland Truss", "555-0102", "Dayton", "billing@heartland.example", "40000.00"),
                ),
            ),
            (
                "INSERT INTO products (sku, name, unit_price) VALUES (%s, %s, %s)",
                (
                    ("PNL-26G", "26ga Ribbed Roof Panel", "145.50"),
                    ("TRM-RDG", "Ridge Cap 10ft", "38.75"),
                    ("DR-OVH12", "12x12 Insulated Overhead Door", "1249.95"),
                ),
            ),
            (
                "INSERT INTO invoices (invoice_no, customer_id, invoice_date, discount_pct, tax_rate, notes, total) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    ("INV-1001", 1, "2026-11-15", "5.00", "8.25", "Deliver to Bay 2.\nCall dock 30m prior.", "1494.66"),
                    ("INV-1002", 2, "2026-11-18", "0.00", "7.50", "Rush shop pickup.", "312.83"),
                ),
            ),
            (
                "INSERT INTO invoice_lines (invoice_id, line_no, product_id, description, qty, unit_price) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    (1, 1, 3, "12x12 Insulated Overhead Door", 1, "1249.95"),
                    (1, 2, 2, "Ridge Cap 10ft", 5, "38.75"),
                    (2, 1, 1, "26ga Ribbed Roof Panel", 2, "145.50"),
                ),
            ),
        ),
    )


def seed_app_b_postgres(connection: object) -> None:
    seed_postgres(
        connection,
        APP_B_PG_DDL,
        (
            (
                "INSERT INTO categories (name, aisle) VALUES (%s, %s)",
                (
                    ("Fasteners", "A1"),
                    ("Steel Coil", "B4"),
                    ("Door Hardware", "C2"),
                ),
            ),
            (
                "INSERT INTO products (sku, name, category_id, unit_cost, on_hand, reorder_level, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    ("SCR-150", "1.5in Metal-to-Wood Screw", 1, "0.0425", 2500, 500, "250ct bags; check zinc coat."),
                    ("COIL-26W", "26ga White Painted Coil (lb)", 2, "1.1875", 420, 150, "Mill cert required."),
                    ("SPR-TORS", "Torsion Spring Pair 2in", 3, "68.5000", 14, 5, "Heavy cycle rated."),
                ),
            ),
            (
                "INSERT INTO stock_movements (product_id, moved_at, movement_type, qty_delta, reference_no, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    (1, "2026-11-10 08:15:00", "RECEIVE", 3000, "PO-881", "Initial pallet delivery"),
                    (1, "2026-11-12 14:30:00", "ADJUST", -500, "WO-501", "Issued to panel line"),
                    (2, "2026-11-14 09:00:00", "RECEIVE", 420, "PO-889", "Coil lot #44A"),
                ),
            ),
        ),
    )


def seed_app_c_postgres(connection: object) -> None:
    seed_postgres(
        connection,
        APP_C_PG_DDL,
        (
            (
                "INSERT INTO products (part_code, title, std_hours) VALUES (%s, %s, %s)",
                (
                    ("ASM-TRUSS30", "30ft Clear-Span Steel Truss", "4.50"),
                    ("ASM-GABLE24", "24ft Gable End Frame", "2.75"),
                ),
            ),
            (
                "INSERT INTO materials (part_code, title, unit_cost, on_hand) VALUES (%s, %s, %s, %s)",
                (
                    ("RAW-TUBE2X2", "2x2 14ga Square Tube (ft)", "2.8750", "1200.000"),
                    ("RAW-PLATE38", "3/8in Gusset Plate (ea)", "4.1250", "350.000"),
                    ("RAW-WIRE035", "ER70S-6 MIG Wire (lb)", "3.4500", "180.500"),
                ),
            ),
            (
                "INSERT INTO bom_items (product_id, material_id, qty_per_unit) VALUES (%s, %s, %s)",
                (
                    (1, 1, "68.500"),
                    (1, 2, "12.000"),
                    (1, 3, "1.250"),
                    (2, 1, "42.000"),
                    (2, 2, "8.000"),
                ),
            ),
            (
                "INSERT INTO work_orders (wo_number, product_id, status, order_qty, scheduled_date, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    ("WO-5001", 1, "Draft", 4, "2026-12-05", "Verify jig #2 alignment before weld."),
                    ("WO-5002", 2, "Completed", 2, "2026-11-28", "Shipped on flatbed #4."),
                ),
            ),
            (
                "INSERT INTO work_order_materials (work_order_id, material_id, required_qty, issued_qty, unit_cost) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    (1, 1, "274.000", "100.000", "2.8750"),
                    (1, 2, "48.000", "48.000", "4.1250"),
                    (2, 1, "84.000", "84.000", "2.8750"),
                ),
            ),
        ),
    )
