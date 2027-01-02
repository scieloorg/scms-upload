from files_storage.separate_assets_command import SeparateAssetsCommand
from upload.models import Package


class Command(SeparateAssetsCommand):
    model = Package
