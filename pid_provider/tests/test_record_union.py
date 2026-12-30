"""
União de registros do mesmo artigo em coleções diferentes (ver
pid_provider.record_union).

Os registros duplicados são criados com o PID v3 já existente em psi: o XML
de psi é registrado com outra paginação e corrigido no banco, como os
registros feitos antes da correção da comparação.
"""

from unittest.mock import patch

from article.models import Article
from package.models import SPSPkg
from pid_provider import record_union
from pid_provider.models import (
    CollectionPidV2,
    OtherPid,
    PidProviderXML,
    PidProviderXMLRegistration,
    XMLVersion,
)
from pid_provider.record_union import select_ids, unite_with_national_record
from pid_provider.tests.test_register_multi_collection import (
    PSI_V2,
    SCL_V2,
    TITLE,
    XML_TEMPLATE,
    RegisterSameArticleInDifferentCollectionsTestBase,
    make_xml_with_pre,
)
from proc.models import ArticleProc
from tracker import choices as tracker_choices

FPAGE = "<fpage>333</fpage>"
OTHER_CONTENT = (
    (TITLE, "Clínica psicanalítica e instituição hospitalar"),
    ("Silva", "Pereira"),
    ("Souza", "Almeida"),
    ("constituição do sujeito", "prática clínica em hospitais"),
)


class RecordUnionTestBase(RegisterSameArticleInDifferentCollectionsTestBase):
    def register_apart(self, pid_v2, journal_acron, collection, replacements=()):
        """Registra o XML como se fosse outro documento e corrige a página"""
        content = XML_TEMPLATE.format(pid_v2=pid_v2, journal_acron=journal_acron)
        for old, new in replacements:
            content = content.replace(old, new)
        content = content.replace(FPAGE, f"<fpage>{PidProviderXML.objects.count()}</fpage>")
        response = self.register(
            make_xml_with_pre(pid_v2, journal_acron, collection, content), pid_v2
        )
        self.assertEqual(response["event_status"], "created")
        PidProviderXML.objects.filter(v3=response["v3"]).update(fpage="333")
        return PidProviderXML.objects.get(v3=response["v3"])

    def register_scl(self, **kwargs):
        return self.register_apart(SCL_V2, "pusp", "scl", **kwargs)

    def register_psi(self, pid_v2=PSI_V2, **kwargs):
        return self.register_apart(pid_v2, "psicousp", "psi", **kwargs)

    def unite(self, item, simulate=False):
        return unite_with_national_record(self.user, item.id, simulate=simulate)

    def assert_not_united(self, item, outcome):
        total = PidProviderXML.objects.count()
        report = self.unite(item)
        self.assertEqual(report["outcome"], outcome)
        self.assertEqual(PidProviderXML.objects.count(), total)
        return report


class UniteWithNationalRecordTest(RecordUnionTestBase):
    def setUp(self):
        super().setUp()
        self.scl_item = self.register_scl()
        self.psi_item = self.register_psi()

    def test_national_record_is_kept_with_the_other_pid_as_alternative(self):
        report = self.unite(self.psi_item)

        self.assertEqual(report["outcome"], record_union.UNITED)
        kept = PidProviderXML.objects.get()
        self.assertEqual(kept.id, self.scl_item.id)
        self.assertEqual(kept.v3, self.scl_item.v3)
        self.assertEqual(kept.v2, SCL_V2)
        self.assert_pids_v2_by_collection(kept)
        self.assertEqual(kept.collections.count(), 2)
        other_pid = OtherPid.objects.get(pid_provider_xml=kept)
        self.assertEqual(other_pid.pid_type, "pid_v3")
        self.assertEqual(other_pid.pid_in_xml, self.psi_item.v3)
        self.assertEqual(kept.other_pid_count, 1)

    def test_versions_of_both_collections_are_kept(self):
        self.unite(self.psi_item)

        kept = PidProviderXML.objects.get()
        self.assertEqual(XMLVersion.objects.filter(pid_provider_xml=kept).count(), 2)
        self.assert_current_version_is_from(kept, self.scl)
        psi_version = kept.get_current_version(collection=self.psi)
        self.assertEqual(psi_version.xml_with_pre.v2, PSI_V2)

    def test_union_is_recorded_in_the_history(self):
        self.unite(self.psi_item)

        event = PidProviderXMLRegistration.objects.get(event_status="united")
        self.assertEqual(event.pid_provider_xml_id, self.scl_item.id)
        self.assertEqual(event.detail["removed"]["v3"], self.psi_item.v3)
        self.assertEqual(event.detail["removed"]["v2"], PSI_V2)
        self.assertEqual(event.detail["kept"]["v3"], self.scl_item.v3)

    def test_simulation_reports_the_same_and_changes_nothing(self):
        updated = PidProviderXML.objects.get(id=self.scl_item.id).updated
        simulated = self.unite(self.psi_item, simulate=True)

        self.assertEqual(PidProviderXML.objects.count(), 2)
        self.assertFalse(OtherPid.objects.exists())
        self.assertFalse(
            PidProviderXMLRegistration.objects.filter(event_status="united").exists()
        )
        self.assertEqual(
            PidProviderXML.objects.get(id=self.scl_item.id).updated, updated
        )
        self.assertEqual(simulated, self.unite(self.psi_item))

    def test_repeating_the_union_changes_nothing(self):
        self.unite(self.psi_item)
        report = self.unite(self.psi_item)

        self.assertEqual(report["outcome"], record_union.ALREADY_UNITED)
        self.assertEqual(OtherPid.objects.count(), 1)

    def test_registering_the_xml_again_does_not_undo_the_union(self):
        self.unite(self.psi_item)
        # o Core ainda atribui a psi o PID v3 que ficou como alternativo
        xml_with_pre = make_xml_with_pre(PSI_V2, "psicousp", "psi")
        xml_with_pre.v3 = self.psi_item.v3
        response = self.register(xml_with_pre, "psi")

        self.assertEqual(response["v3"], self.scl_item.v3)
        self.assertEqual(PidProviderXML.objects.get().v3, self.scl_item.v3)
        self.assertEqual(OtherPid.objects.count(), 1)

    def test_package_and_article_follow_the_kept_record(self):
        collection_pid_v2 = CollectionPidV2.objects.get(pid_provider_xml=self.psi_item)
        sps_pkg = SPSPkg(creator=self.user)
        sps_pkg.set_collection_pid_v2(collection_pid_v2)
        sps_pkg.save()
        article = Article(creator=self.user, pid_v3=self.psi_item.v3)
        article.set_collection_pid_v2(collection_pid_v2)
        article.save()
        article_proc = ArticleProc.objects.create(
            creator=self.user, collection=self.psi, pid=PSI_V2, sps_pkg=sps_pkg
        )

        report = self.unite(self.psi_item)

        self.assertEqual(report["outcome"], record_union.UNITED)
        self.assertEqual(report["to_reprocess"], 1)
        sps_pkg.refresh_from_db()
        article.refresh_from_db()
        article_proc.refresh_from_db()
        self.assertEqual(sps_pkg.ppx_id, self.scl_item.id)
        self.assertEqual(sps_pkg.pid_v3, self.scl_item.v3)
        self.assertEqual(sps_pkg.collection_pid_v2_id, collection_pid_v2.id)
        self.assertEqual(article.pp_xml_id, self.scl_item.id)
        self.assertEqual(article.pid_v3, self.scl_item.v3)
        self.assertEqual(
            article_proc.xml_status, tracker_choices.PROGRESS_STATUS_REPROC
        )

    def test_records_made_before_collection_pid_v2(self):
        CollectionPidV2.objects.all().delete()

        self.assertEqual(self.unite(self.psi_item)["outcome"], record_union.UNITED)
        kept = PidProviderXML.objects.get()
        self.assert_pids_v2_by_collection(kept)
        for collection in (self.scl, self.psi):
            self.assertIsNotNone(kept.get_current_version(collection=collection))

    def test_failure_leaves_both_records_unchanged(self):
        with patch.object(
            record_union, "update_pid_v3", side_effect=RuntimeError("failure")
        ), self.assertRaises(RuntimeError):
            self.unite(self.psi_item)

        self.assertEqual(PidProviderXML.objects.count(), 2)
        self.assertFalse(OtherPid.objects.exists())
        self.assertEqual(
            CollectionPidV2.objects.filter(pid_provider_xml=self.psi_item).count(), 1
        )


class IdentifyNationalRecordTest(RecordUnionTestBase):
    def test_pid_v2_with_different_issue_order(self):
        # 2005 n.3: 20050002 em scl e 20050003 em psi
        self.register_scl()
        psi_item = self.register_psi(pid_v2="S1678-51772009000400007")
        self.assertEqual(self.unite(psi_item)["outcome"], record_union.UNITED)

    def test_wrong_pub_year_is_ignored(self):
        self.register_scl()
        psi_item = self.register_psi()
        PidProviderXML.objects.filter(id=psi_item.id).update(pub_year="2010")
        self.assertEqual(self.unite(psi_item)["outcome"], record_union.UNITED)

    def test_other_year(self):
        self.register_scl()
        psi_item = self.register_psi(pid_v2="S1678-51772008000300003")
        self.assert_not_united(psi_item, record_union.NO_PAIR)

    def test_other_page(self):
        self.register_scl()
        psi_item = self.register_psi()
        PidProviderXML.objects.filter(id=psi_item.id).update(fpage="334")
        self.assert_not_united(psi_item, record_union.NO_PAIR)

    def test_other_article_in_the_same_page(self):
        self.register_scl()
        psi_item = self.register_psi(replacements=OTHER_CONTENT)
        self.assert_not_united(psi_item, record_union.DIFFERENT_CONTENT)

    def test_without_page(self):
        self.register_scl()
        psi_item = self.register_psi()
        PidProviderXML.objects.filter(id=psi_item.id).update(fpage=None)
        self.assert_not_united(psi_item, record_union.NOT_ENOUGH_DATA)

    def test_two_records_of_the_same_collection_are_ambiguous(self):
        self.register_scl()
        items = [
            self.register_psi(),
            self.register_psi(pid_v2="S1678-51772009000300013"),
        ]
        for item in items:
            self.assert_not_united(item, record_union.AMBIGUOUS)

    def test_collection_already_registered_in_the_national_record(self):
        scl_item = self.register_scl()
        psi_item = self.register_psi()
        CollectionPidV2.objects.create(
            creator=self.user,
            pid_provider_xml=scl_item,
            collection=self.psi,
            pid_v2="S1678-51772009000300013",
        )
        self.assert_not_united(psi_item, record_union.COLLECTION_ALREADY_REGISTERED)


class SelectIdsTest(RecordUnionTestBase):
    def setUp(self):
        super().setUp()
        self.scl_item = self.register_scl()
        self.psi_item = self.register_psi()

    def test_records_of_national_collection_are_not_selected(self):
        self.assertEqual(select_ids(), [self.psi_item.id])
        self.assertEqual(select_ids(collection_acron="scl"), [])

    def test_filters(self):
        self.assertEqual(select_ids("psi", "psicousp", "2009"), [self.psi_item.id])
        self.assertEqual(select_ids("psi", "psicousp", "2010"), [])
        self.assertEqual(select_ids("psi", "other"), [])
