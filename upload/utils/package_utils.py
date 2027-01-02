import os
from tempfile import TemporaryDirectory

from lxml import etree
from packtools import SPPackage
from packtools.domain import HTMLGenerator

from .file_utils import (
    get_file_url,
    get_optimised_package_dirname,
    get_optimised_xml_content,
    get_xml_content_from_zip,
)
from .xml_utils import get_xml_strio_for_preview

JS_ARTICLE = "/static/js/articles.js"
CSS_ARTICLE = "/static/css/article-styles.css"


def optimise_package(source, target):
    with TemporaryDirectory() as workdir:
        package = SPPackage.from_file(source, workdir)
        package.optimise(new_package_file_path=target, preserve_files=True)


def render_html(zip_filename, xml_path, language, use_optimised_package=True):
    xmlstr = None
    if use_optimised_package and xml_path:
        xmlstr = get_optimised_xml_content(zip_filename, xml_path)
    if xmlstr is None:
        xmlstr = get_xml_content_from_zip(zip_filename, xml_path)

    dirname, filename = os.path.split(get_optimised_package_dirname(zip_filename))
    dir_optz = get_file_url(dirname=dirname, filename=filename)
    return generate_preview_html(xmlstr, language, dirname=dir_optz)


def generate_preview_html(xmlstr, language, dirname="", urls=None):
    xmltree_strio = get_xml_strio_for_preview(xmlstr, dirname, urls)

    html = HTMLGenerator.parse(
        xmltree_strio, valid_only=False, js=JS_ARTICLE, css=CSS_ARTICLE
    ).generate(language)

    return etree.tostring(html, encoding="unicode", method="html")
