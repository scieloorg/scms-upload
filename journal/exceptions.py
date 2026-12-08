class GetOrCreateOfficialJournalError(Exception): ...


class JournalProcUpdateError(Exception): ...


class MissionCreateOrUpdateError(Exception): ...


class MissionGetError(Exception): ...


class SubjectCreationOrUpdateError(Exception): ...


class JournalHistoryNotFoundError(Exception):
    """
    Periódico sem histórico (JournalHistory) na coleção: não é possível
    saber se a coleção é vigente.
    """

    def __init__(self, journal_collection):
        self.journal_collection = journal_collection
        self.collection = journal_collection.collection
        super().__init__(
            f"Journal {journal_collection.journal} has no history in the collection "
            f"{journal_collection.collection and journal_collection.collection.acron}: "
            "register the journal history on core.scielo.org"
        )


class JournalCurrentCollectionsError(Exception):
    """
    Não foi possível identificar a situação do periódico em alguma coleção.

    current_collections: coleções vigentes identificadas
    errors: motivo de bloqueio por coleção
    """

    def __init__(self, journal, current_collections, errors):
        self.journal = journal
        self.current_collections = current_collections
        self.errors = errors
        super().__init__(
            f"Unable to identify the current collections of {journal}: "
            + "; ".join(str(e) for e in errors)
        )
