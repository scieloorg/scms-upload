from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("team", "0007_validate_contract_date_range"),
        ("upload", "0022_package_xml_review_closed_for_resubmission"),
    ]
    operations = [
        migrations.RemoveIndex(
            "collectionteammember", "team_collec_collect_0ee96e_idx"
        ),
        migrations.RemoveIndex(
            "collectionteammember", "team_collec_user_id_6382ef_idx"
        ),
        migrations.RenameField("collectionteammember", "is_active_member", "is_active"),
        migrations.RenameModel("CollectionTeamMember", "CollectionMembership"),
        migrations.RemoveIndex("companyteammember", "team_compan_company_9915d9_idx"),
        migrations.RemoveIndex("companyteammember", "team_compan_user_id_cecff1_idx"),
        migrations.RenameField("companyteammember", "is_active_member", "is_active"),
        migrations.RenameModel("CompanyTeamMember", "CompanyMembership"),
        migrations.RemoveIndex("journalteammember", "team_journa_journal_d9a41d_idx"),
        migrations.RemoveIndex("journalteammember", "team_journa_user_id_dfe846_idx"),
        migrations.RenameField("journalteammember", "is_active_member", "is_active"),
        migrations.RenameModel("JournalTeamMember", "JournalMembership"),
    ]
