"""
PID v3 do artigo que está em mais de uma coleção: prevalece o da coleção
nacional (ver PidProviderXML.updates_pid_v3)
"""

from pid_provider.models import OtherPid, PidProviderXML
from pid_provider.tests.test_register_multi_collection import (
    RegisterSameArticleInDifferentCollectionsTestBase,
)
from pid_provider.tests.test_same_article_different_body_beginning import (
    psi_xml,
    scl_xml,
)

PSI_CORE_V3 = "PsiCorePidV3NewAAAAAAAA"
SCL_CORE_V3 = "SclCorePidV3NewAAAAAAAA"


class PidV3OfNationalCollectionTest(RegisterSameArticleInDifferentCollectionsTestBase):
    """
    O Core pode atribuir outro PID v3 ao XML de psi, se não o reconhece: o
    registro mantém o PID v3 de scl e guarda o outro como alternativo
    """

    def get_alternative_pids(self, registered):
        return list(
            OtherPid.objects.filter(
                pid_provider_xml=registered, pid_type="pid_v3"
            ).values_list("pid_in_xml", flat=True)
        )

    def test_pid_v3_of_thematic_collection_becomes_alternative(self):
        first = self.register(scl_xml(), "first")
        xml_with_pre = psi_xml(v3=PSI_CORE_V3)
        second = self.register(xml_with_pre, "second")

        registered = self.assert_same_article_registered_once(first, second)
        self.assertEqual(xml_with_pre.v3, first["v3"])
        self.assertEqual(self.get_alternative_pids(registered), [PSI_CORE_V3])
        self.assertEqual(registered.other_pid_count, 1)

    def test_registering_again_does_not_duplicate_the_alternative_pid(self):
        first = self.register(scl_xml(), "first")
        for i in range(2):
            self.register(psi_xml(v3=PSI_CORE_V3), "second")
        PidProviderXML.register(
            psi_xml(v3=PSI_CORE_V3), "second", self.user, force_update=True
        )

        registered = PidProviderXML.objects.get()
        self.assertEqual(registered.v3, first["v3"])
        self.assertEqual(self.get_alternative_pids(registered), [PSI_CORE_V3])

    def test_pid_v3_of_national_collection_replaces_the_registered(self):
        self.register(psi_xml(v3=PSI_CORE_V3), "first")
        second = self.register(scl_xml(v3=SCL_CORE_V3), "second")

        registered = PidProviderXML.objects.get()
        self.assertEqual(second["v3"], SCL_CORE_V3)
        self.assertEqual(registered.v3, SCL_CORE_V3)
        self.assertEqual(self.get_alternative_pids(registered), [PSI_CORE_V3])

    def test_article_registered_before_collection_pid_v2_keeps_the_pid_v3(self):
        first = self.register(scl_xml(), "first")
        registered = PidProviderXML.objects.get()
        registered.collection_pids_v2.all().delete()

        second = self.register(psi_xml(v3=PSI_CORE_V3), "second")

        self.assertEqual(second["v3"], first["v3"])

    def test_article_in_a_single_collection_accepts_the_pid_v3_of_its_xml(self):
        self.register(psi_xml(), "first")
        second = self.register(psi_xml(v3=PSI_CORE_V3), "second")

        self.assertEqual(second["v3"], PSI_CORE_V3)
