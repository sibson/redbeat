import json
import re
from pathlib import Path
from unittest.mock import Mock, patch

from celery.contrib.testing.app import TestApp
from celery.schedules import solar

from redbeat import RedBeatScheduler, RedBeatSchedulerEntry
from redbeat.checks import KEY_EXPIRY_CHECK_MODES
from redbeat.decoder import RedBeatJSONDecoder
from redbeat.schedulers import REDBEAT_INTERNAL_OPTIONS, RedBeatConfig
from tests.basecase import RedBeatCase

DOCS = {path.stem: path.read_text() for path in (Path(__file__).parents[1] / 'docs').glob('*.md')}


def code_blocks(page, language):
    return re.findall(rf'^```{language}\n(.*?)^```', DOCS[page], re.MULTILINE | re.DOTALL)


def setting(name):
    return DOCS['config'].split(f'\n## `{name}`\n')[1].split('\n## ')[0]


class test_Docs(RedBeatCase):
    def json_samples(self):
        samples = [json.loads(s, cls=RedBeatJSONDecoder) for s in code_blocks('tasks', 'json')]
        definitions = [sample for sample in samples if 'last_run_at' not in sample]
        metas = [sample for sample in samples if 'last_run_at' in sample]
        return definitions, metas

    def test_definition_samples_match_what_save_stores(self):
        definitions, _ = self.json_samples()

        self.assertTrue(definitions)
        for definition in definitions:
            with self.subTest(definition['name']):
                entry = RedBeatSchedulerEntry(app=self.app, **definition).save()
                stored = RedBeatSchedulerEntry.load_definition(entry.key, app=self.app)
                self.assertEqual(stored, {'options': {}, **definition})

    def test_meta_sample_matches_what_next_stores(self):
        _, [meta] = self.json_samples()
        ran_before = {**meta, 'total_run_count': meta['total_run_count'] - 1}

        entry = self.create_entry(**ran_before).next(last_run_at=meta['last_run_at'])

        self.assertEqual(RedBeatSchedulerEntry.load_meta(entry.key, app=self.app), meta)

    def test_quoted_log_line_for_a_missing_hash(self):
        [quoted] = [block for block in code_blocks('config', 'text') if 'Failed to load' in block]
        scheduler = RedBeatScheduler(self.app, lazy=True)
        self.app.redbeat_redis.zadd(self.app.redbeat_conf.schedule_key, {'redbeat:some-task': 0})

        with self.assertLogs('celery.beat', 'ERROR') as logs:
            scheduler.schedule

        self.assertEqual(logs.records[0].getMessage(), ' '.join(quoted.split()))

    def test_key_expiry_check_modes(self):
        modes = re.findall(r"`'(\w+)'`", setting('redbeat_key_expiry_check'))
        self.assertEqual(set(modes), set(KEY_EXPIRY_CHECK_MODES))

    def test_options_redbeat_keeps_for_itself(self):
        text = setting('redbeat_redis_options')
        [options] = re.findall(r'\(([^()]*`retry_period`[^()]*)\)', text)
        self.assertCountEqual(re.findall(r'`(\w+)`', options), REDBEAT_INTERNAL_OPTIONS)

    def test_broker_fallback_removal_date(self):
        app = TestApp(
            config={
                'broker_url': 'redis://',
                'broker_transport_options': {'visibility_timeout': 3600},
                'broker_use_ssl': True,
            }
        )
        with self.assertWarns(DeprecationWarning) as caught:
            RedBeatConfig(app)

        removal_date = re.compile(r'release\s+after\s+([\d-]+)')
        documented = set(removal_date.findall(DOCS['config']))
        warned = [removal_date.findall(str(w.message)) for w in caught.warnings]
        self.assertEqual(warned, [list(documented)] * 3)

    def test_default_keys(self):
        conf = RedBeatConfig(TestApp(config={'redbeat_redis_url': 'redis://'}))
        text = '\n'.join(DOCS.values()).replace('<redbeat_key_prefix>', conf.key_prefix)

        self.assertIn(f"defaults to `'{conf.key_prefix}'`", setting('redbeat_key_prefix'))
        self.assertEqual(
            set(re.findall(r'redbeat::\w+', text)),
            {conf.schedule_key, conf.statics_key, conf.lock_key},
        )

    def test_default_lock_timeout(self):
        scheduler = RedBeatScheduler(self.app, lazy=True)
        text = setting('redbeat_lock_timeout')

        self.assertIn(f'`{scheduler.lock_timeout}` seconds', text)
        self.assertIn(f'`{scheduler.max_interval}`', text)

    @patch.dict('sys.modules', ephem=Mock())
    def test_solar_schedules_are_not_stored(self):
        entry = self.create_entry(s=solar('sunset', lat=0, lon=0))
        with self.assertRaisesRegex(TypeError, 'solar is not JSON serializable'):
            entry.save()
