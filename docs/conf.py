from redbeat import __version__ as release

project = 'Celery Redbeat'
copyright = '2019, Marc Sibson'
author = 'Marc Sibson'

version = '.'.join(release.split('.')[:2])

extensions = ['myst_parser']
source_suffix = {'.md': 'markdown'}
root_doc = 'index'
exclude_patterns = ['_build', 'Thumbs.db', '.DS_Store']

myst_heading_anchors = 3

html_theme = 'alabaster'
