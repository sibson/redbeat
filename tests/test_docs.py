import json
import re
from pathlib import Path

from celery.contrib.testing.app import TestApp

from redbeat import RedBeatScheduler, RedBeatSchedulerEntry
from redbeat.checks import DEFAULT_KEY_EXPIRY_CHECK, KEY_EXPIRY_CHECK_MODES
from redbeat.schedulers import REDBEAT_INTERNAL_OPTIONS, RedBeatConfig
from tests.basecase import RedBeatCase

DOCS = {path.stem: path.read_text() for path in (Path(__file__).parents[1] / 'docs').glob('*.md')}


def code_blocks(page, language):
    return re.findall(rf'^```{language}\n(.*?)^```', DOCS[page], re.MULTILINE | re.DOTALL)


def setting(name):
    return DOCS['config'].split(f'\n## `{name}`\n')[1].split('\n## ')[0]


class test_Docs(RedBeatCase):
    def stored(self, entry, field):
        return json.loads(self.app.redbeat_redis.hget(entry.key, field))

    def test_definition_samples_match_what_save_stores(self):
        samples = [block for block in code_blocks('tasks', 'json') if 'last_run_at' not in block]

        self.assertTrue(samples)
        for sample in samples:
            definition = RedBeatSchedulerEntry.decode_definition(sample)
            with self.subTest(definition['name']):
                entry = RedBeatSchedulerEntry(app=self.app, **definition).save()

                stored = self.stored(entry, 'definition')
                expected = {'options': {}, **json.loads(sample)}
                expected['schedule'] = {**stored['schedule'], **expected['schedule']}
                self.assertEqual(stored, expected)

    def test_meta_sample_matches_what_next_stores(self):
        [sample] = [block for block in code_blocks('tasks', 'json') if 'last_run_at' in block]
        meta = RedBeatSchedulerEntry.decode_meta(sample)
        ran_before = {**meta, 'total_run_count': meta['total_run_count'] - 1}

        entry = self.create_entry(**ran_before).save().next(last_run_at=meta['last_run_at'])

        self.assertEqual(self.stored(entry, 'meta'), json.loads(sample))

    def test_quoted_log_line_for_a_missing_hash(self):
        [quoted] = [block for block in code_blocks('config', 'text') if 'Failed to load' in block]
        scheduler = RedBeatScheduler(self.app, lazy=True)
        self.app.redbeat_redis.zadd(self.app.redbeat_conf.schedule_key, {'redbeat:some-task': 0})

        with self.assertLogs('celery.beat', 'ERROR') as logs:
            scheduler.schedule

        self.assertEqual(logs.records[0].getMessage(), ' '.join(quoted.split()))

    def test_key_expiry_check_modes(self):
        text = setting('redbeat_key_expiry_check')
        self.assertEqual(set(re.findall(r"`'(\w+)'`", text)), set(KEY_EXPIRY_CHECK_MODES))
        self.assertEqual(re.findall(r"`'(\w+)'`.*default", text), [DEFAULT_KEY_EXPIRY_CHECK])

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
        warnings = '\n'.join(str(w.message) for w in caught.warnings)
        self.assertEqual(
            set(removal_date.findall(DOCS['config'])), set(removal_date.findall(warnings))
        )

    def test_default_keys(self):
        conf = RedBeatConfig(TestApp(config={'redbeat_redis_url': 'redis://'}))
        text = '\n'.join(DOCS.values()).replace('<redbeat_key_prefix>', conf.key_prefix)

        self.assertIn(f"defaults to `'{conf.key_prefix}'`", setting('redbeat_key_prefix'))
        self.assertEqual(
            set(re.findall(r'redbeat:(?:schedule|statics|lock|:\w+)\b', text)),
            {conf.schedule_key, conf.statics_key, conf.lock_key},
        )

    def test_default_lock_timeout(self):
        scheduler = RedBeatScheduler(self.app, lazy=True)
        text = setting('redbeat_lock_timeout')

        self.assertIn(f'`{scheduler.lock_timeout}` seconds', text)
        self.assertIn(f'`{scheduler.max_interval}`', text)
