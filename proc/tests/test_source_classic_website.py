from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from collection.models import Collection
from migration.models import MigratedIssue
from proc import source_classic_website
from proc.exceptions import IncompleteIdFileReadingError
from proc.models import IssueProc


def make_item(pid, date):
    item = MagicMock()
    item.pid = pid
    item.date = date
    item.data = {"pid": pid}
    return item


def make_issue_item(pid, date):
    """Registro de issue.id; sem data de atualização, não tem v091."""
    item = make_item(pid, date)
    item.data = {
        "v035": [{"_": pid[:9]}],
        "v880": [{"_": pid}],
        "v093": [{"_": "20120101"}],
    }
    if date:
        item.data["v091"] = [{"_": date}]
    return item


@patch("proc.source_classic_website.MigratedFile")
@patch("proc.source_classic_website.modified_date", return_value="2024-01-01")
class RegisterIdFileRecordsTest(TestCase):
    """
    register_id_file_records: sem force_update, lê os registros cujo par
    (PID, data de atualização) ainda não está registrado para a coleção e
    o content_type: novos ou atualizados, independentemente da ordem dos
    registros no arquivo e de leitura interrompida.
    """

    def setUp(self):
        self.user = get_user_model().objects.create(username="u")
        self.collection = Collection.objects.create(acron="scl", creator=self.user)
        other = Collection.objects.create(acron="arg", creator=self.user)
        for collection, pid, date in [
            (self.collection, "0034-891020240001", "20240110"),
            (self.collection, "0001-371420240001", "20240105"),
            # outra coleção: não é considerada
            (other, "0034-891020240009", "20260101"),
        ]:
            MigratedIssue.objects.create(
                collection=collection,
                pid=pid,
                content_type="issue",
                isis_updated_date=date,
                creator=self.user,
            )

    def _register(self, items, force_update=False, content_type="issue"):
        proc_class = MagicMock()
        id_file = MagicMock()
        id_file.items.return_value = items
        self.completed = source_classic_website.register_id_file_records(
            self.user,
            self.collection,
            "/bases/issue/issue.id",
            lambda: id_file,
            proc_class,
            content_type,
            force_update,
        )
        registered = [
            call.args[2]
            for call in proc_class.register_classic_website_data.call_args_list
        ]
        return registered, id_file

    def test_le_somente_registros_novos_ou_atualizados(
        self, mock_modified_date, mock_migrated_file
    ):
        mock_migrated_file.has_changes.return_value = True
        items = [
            # registrado, sem atualização
            make_item("0034-891020240001", "20240110"),
            # registrado, atualizado (mesmo com data anterior a outras)
            make_item("0001-371420240001", "20240107"),
            # novo, com data antiga (ex.: leitura interrompida antes dele)
            make_item("0034-891020240002", "20230101"),
            # registrado somente em outra coleção: novo nesta
            make_item("0034-891020240009", "20260101"),
            # sem data, ainda não registrado: novo
            make_item("0034-891020240003", None),
            # sem data, já registrado: não há como saber se foi atualizado
            make_item("0034-891020240001", None),
        ]

        registered, id_file = self._register(items)

        id_file.items.assert_called_once_with()
        self.assertEqual(
            registered,
            [
                "0001-371420240001",
                "0034-891020240002",
                "0034-891020240009",
                "0034-891020240003",
            ],
        )
        mock_migrated_file.create_or_update.assert_called_once()

    def test_sem_registros_do_content_type_le_tudo(
        self, mock_modified_date, mock_migrated_file
    ):
        mock_migrated_file.has_changes.return_value = True
        items = [
            make_item("0001-0001", "20240110"),
            make_item("0002-0002", None),
        ]

        registered, _ = self._register(items, content_type="journal")

        self.assertEqual(registered, ["0001-0001", "0002-0002"])

    def test_force_update_le_tudo(self, mock_modified_date, mock_migrated_file):
        mock_migrated_file.has_changes.return_value = True
        items = [make_item("0034-891020240001", "20240110")]

        registered, _ = self._register(items, force_update=True)

        self.assertEqual(registered, ["0034-891020240001"])

    def test_arquivo_sem_mudancas_nao_e_lido(
        self, mock_modified_date, mock_migrated_file
    ):
        mock_migrated_file.has_changes.return_value = False

        _, id_file = self._register([])

        self.assertIs(self.completed, True)
        id_file.items.assert_not_called()
        mock_migrated_file.create_or_update.assert_not_called()

    def test_leitura_interrompida_nao_marca_como_lido(
        self, mock_modified_date, mock_migrated_file
    ):
        mock_migrated_file.has_changes.return_value = True

        def items(since=None):
            yield make_item("0034-891020240002", "20240110")
            raise OSError("interrompido")

        proc_class = MagicMock()
        id_file = MagicMock()
        id_file.items.side_effect = items
        with patch("proc.source_classic_website.UnexpectedEvent") as mock_event:
            source_classic_website.register_id_file_records(
                self.user,
                self.collection,
                "/bases/issue/issue.id",
                lambda: id_file,
                proc_class,
                "issue",
                False,
            )

        # o registro lido antes da interrupção é registrado
        proc_class.register_classic_website_data.assert_called_once()
        # o arquivo será lido novamente na próxima execução
        mock_migrated_file.create_or_update.assert_not_called()
        mock_event.create.assert_called_once()

    @override_settings(
        RESUMABLE_TASK_TIME_BUDGET=270, RESUMABLE_TASK_SOFT_TIME_LIMIT=3600
    )
    @patch("proc.source_classic_website.UnexpectedEvent")
    @patch("proc.source_classic_website.time")
    def test_leitura_para_antes_do_fim_do_orcamento_da_tarefa(
        self, mock_time, mock_event, mock_modified_date, mock_migrated_file
    ):
        mock_migrated_file.has_changes.return_value = True
        # início e verificação antes de cada registro: 2/3 de 270s = 180s
        mock_time.monotonic.side_effect = [1000, 1001, 1180, 1181]
        items = [make_item(f"0034-89102024000{i}", "20240120") for i in (2, 3, 4, 5)]

        registered, _ = self._register(items)

        self.assertEqual(registered, ["0034-891020240002", "0034-891020240003"])
        self.assertIs(self.completed, False)
        # o arquivo será lido novamente na próxima execução
        mock_migrated_file.create_or_update.assert_not_called()
        self.assertIsInstance(
            mock_event.create.call_args.kwargs["e"], IncompleteIdFileReadingError
        )

    @override_settings(
        RESUMABLE_TASK_TIME_BUDGET=270, RESUMABLE_TASK_SOFT_TIME_LIMIT=3600
    )
    @patch("proc.source_classic_website.UnexpectedEvent")
    @patch("proc.source_classic_website.time")
    def test_retomada_registra_uma_vez_os_registros_sem_data(
        self, mock_time, mock_event, mock_modified_date, mock_migrated_file
    ):
        mock_migrated_file.has_changes.return_value = True
        items = [
            make_issue_item("1415-790X20120001", "20120301"),
            make_issue_item("1415-790X20120002", None),
            make_issue_item("1415-790X20130001", None),
            make_issue_item("1415-790X20130002", "20130601"),
        ]
        id_file = MagicMock()
        id_file.items.return_value = items
        args = (
            self.user,
            self.collection,
            "/bases/issue/issue.id",
            lambda: id_file,
            IssueProc,
            "issue",
            False,
        )
        issue_procs = IssueProc.objects.filter(pid__startswith="1415-790X")

        # interrompida antes do terceiro registro
        mock_time.monotonic.side_effect = [1000, 1001, 1002, 1181]
        self.assertIs(source_classic_website.register_id_file_records(*args), False)
        self.assertEqual(issue_procs.count(), 2)

        mock_time.monotonic.side_effect = None
        mock_time.monotonic.return_value = 2000
        self.assertIs(source_classic_website.register_id_file_records(*args), True)
        self.assertEqual(
            sorted(issue_procs.values_list("pid", flat=True)),
            [item.pid for item in items],
        )

        # todos registrados: nada a registrar novamente
        with patch.object(IssueProc, "register_classic_website_data") as mock_register:
            source_classic_website.register_id_file_records(*args)
        mock_register.assert_not_called()

    @override_settings(
        CELERY_TASK_SOFT_TIME_LIMIT=1,
        RESUMABLE_TASK_TIME_BUDGET=270,
        RESUMABLE_TASK_SOFT_TIME_LIMIT=3600,
    )
    def test_limite_global_do_celery_nao_limita_a_leitura(
        self, mock_modified_date, mock_migrated_file
    ):
        # as tarefas que leem os arquivos têm limites próprios (RESUMABLE_TASK_*)
        self.assertEqual(source_classic_website.get_id_file_reading_time_limit(), 180)

    def test_falha_em_registro_individual_marca_como_lido(
        self, mock_modified_date, mock_migrated_file
    ):
        mock_migrated_file.has_changes.return_value = True
        proc_class = MagicMock()
        proc_class.register_classic_website_data.side_effect = [
            ValueError("registro invalido"),
            None,
        ]
        id_file = MagicMock()
        id_file.items.return_value = [
            make_item("0034-891020240002", "20240110"),
            make_item("0034-891020240004", "20240111"),
        ]
        with patch("proc.source_classic_website.UnexpectedEvent") as mock_event:
            source_classic_website.register_id_file_records(
                self.user,
                self.collection,
                "/bases/issue/issue.id",
                lambda: id_file,
                proc_class,
                "issue",
                False,
            )

        self.assertEqual(proc_class.register_classic_website_data.call_count, 2)
        mock_event.create.assert_called_once()
        mock_migrated_file.create_or_update.assert_called_once()


@patch("proc.source_classic_website.register_id_file_records")
class CreateOrUpdateMigratedTest(TestCase):
    """Os chamadores passam o método (sem chamá-lo) e a classe do proc."""

    def test_journal(self, mock_register):
        classic_website = MagicMock()

        source_classic_website.create_or_update_migrated_journal(
            "user", "collection", classic_website, True
        )

        mock_register.assert_called_once_with(
            "user",
            "collection",
            classic_website.classic_website_paths.title_path,
            classic_website.get_journals_id_file,
            source_classic_website.JournalProc,
            "journal",
            True,
        )

    def test_issue(self, mock_register):
        classic_website = MagicMock()

        source_classic_website.create_or_update_migrated_issue(
            "user", "collection", classic_website, False
        )

        mock_register.assert_called_once_with(
            "user",
            "collection",
            classic_website.classic_website_paths.issue_path,
            classic_website.get_issues_id_file,
            source_classic_website.IssueProc,
            "issue",
            False,
        )


@patch("proc.source_classic_website.MigratedFile")
@patch("proc.source_classic_website.modified_date", return_value="2024-01-01")
class RegisterIdFileRecordsGetIdFileTest(TestCase):
    """get_id_file é chamado (get_id_file()), não usado como o próprio id file."""

    def test_get_id_file_e_chamado(self, mock_modified_date, mock_migrated_file):
        mock_migrated_file.has_changes.return_value = True

        class FakeIdFile:
            def items(self, since=None):
                return [make_item("0034-8910", "20240110")]

        class FakeClassicWebsite:
            def get_journals_id_file(self):
                return FakeIdFile()

        user = get_user_model().objects.create(username="u2")
        collection = Collection.objects.create(acron="xyz", creator=user)
        proc_class = MagicMock()
        with patch("proc.source_classic_website.UnexpectedEvent") as mock_event:
            source_classic_website.register_id_file_records(
                user,
                collection,
                "/bases/title/title.id",
                FakeClassicWebsite().get_journals_id_file,
                proc_class,
                "journal",
                False,
            )

        mock_event.create.assert_not_called()
        proc_class.register_classic_website_data.assert_called_once_with(
            user, collection, "0034-8910", {"pid": "0034-8910"}, "journal", False
        )
        mock_migrated_file.create_or_update.assert_called_once()
