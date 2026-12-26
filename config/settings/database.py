def tuned(config):
    """
    Let SQLite serve pages while the background checks write. Writers take turns
    from the start of a transaction, instead of failing halfway through it.
    """
    if config['ENGINE'].endswith('sqlite3'):
        config.setdefault('OPTIONS', {}).update(
            timeout=60, transaction_mode='IMMEDIATE',
            init_command='PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;',
        )
    return config
