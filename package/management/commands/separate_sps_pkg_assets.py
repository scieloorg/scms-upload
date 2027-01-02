from files_storage.separate_assets_command import SeparateAssetsCommand
from package.models import SPSPkg


class Command(SeparateAssetsCommand):
    model = SPSPkg
