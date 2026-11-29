"""DB connectivity probe used by health_check.ps1. Prints PASS or FAIL <detail>."""

import asyncio


def _dsn() -> str:
    from sia.config import load_settings

    return load_settings().effective_db_dsn()


async def main() -> None:
    try:
        import asyncpg
    except ImportError as err:
        print(f"FAIL ImportError {err}")
        return
    try:
        conn = await asyncpg.connect(_dsn(), timeout=6)
        value = await conn.fetchval("SELECT 1")
        await conn.close()
        print("PASS" if value == 1 else f"FAIL unexpected value {value!r}")
    except Exception as err:  # noqa: BLE001
        print(f"FAIL {type(err).__name__}: {err}"[:160])


if __name__ == "__main__":
    asyncio.run(main())
