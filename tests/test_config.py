import warnings
from unittest import mock

from celery import Celery, current_app
from celery.contrib.testing.app import TestApp

from redbeat.schedulers import RedBeatConfig, get_redis
from tests.basecase import AppCase


class test_RedBeatConfig(AppCase):
    def setup(self):
        self.conf = RedBeatConfig(self.app)

    def test_app(self):
        self.assertEqual(self.app, self.conf.app)

    def test_app_defaults_to_the_current_app(self):
        self.addCleanup(current_app._get_current_object().set_current)
        self.app.set_current()
        self.app.conf.broker_url = 'redis://current-app/0'

        conf = RedBeatConfig()

        self.assertIs(conf.app, self.app)
        self.assertEqual(conf.redis_url, 'redis://current-app/0')

    def test_lock_timeout(self):
        # the config only has the lock_timeout if it was overidden
        # via the REDBEAT_LOCK_TIMEOUT, see test_scheduler.py for real test
        self.assertEqual(self.conf.lock_timeout, None)

    def test_key_prefix_default(self):
        self.assertEqual(self.conf.key_prefix, 'redbeat:')

    def test_other_keys(self):
        self.assertEqual(self.conf.schedule_key, self.conf.key_prefix + ':schedule')
        self.assertEqual(self.conf.statics_key, self.conf.key_prefix + ':statics')
        self.assertEqual(self.conf.lock_key, self.conf.key_prefix + ':lock')

    def test_key_prefix_override(self):
        self.app.conf.redbeat_key_prefix = 'test-prefix:'
        self.conf = RedBeatConfig(self.app)
        self.assertEqual(self.conf.key_prefix, 'test-prefix:')

    def test_lock_key_of_false_disables_the_lock(self):
        self.app.conf.redbeat_lock_key = False
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            self.conf = RedBeatConfig(self.app)

        self.assertIs(self.conf.lock_key, False)
        self.assertFalse(any('redbeat_lock_key' in str(w.message) for w in caught))

    def test_lock_key_of_none_disables_the_lock_but_is_deprecated(self):
        for name in ('redbeat_lock_key', 'REDBEAT_LOCK_KEY'):
            with self.subTest(name):
                app = TestApp(config={name: None})
                with self.assertLogs('celery.beat', 'WARNING') as logs:
                    with self.assertWarnsRegex(DeprecationWarning, 'redbeat_lock_key = False'):
                        conf = RedBeatConfig(app)

                self.assertIsNone(conf.lock_key)
                self.assertIn('redbeat_lock_key = False', '\n'.join(logs.output))

    def test_lock_key_override(self):
        self.app.conf.redbeat_lock_key = ":custom"
        self.conf = RedBeatConfig(self.app)
        self.assertEqual(self.conf.lock_key, 'redbeat::custom')

    def test_key_expiry_check_default(self):
        self.assertEqual(self.conf.key_expiry_check, 'error')

    def test_key_expiry_check_override(self):
        self.app.conf.redbeat_key_expiry_check = 'RAISE'
        self.conf = RedBeatConfig(self.app)
        self.assertEqual(self.conf.key_expiry_check, 'raise')

    def test_key_expiry_check_unknown_value_falls_back_to_the_default(self):
        self.app.conf.redbeat_key_expiry_check = 'shout'

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            self.conf = RedBeatConfig(self.app)

        self.assertEqual(self.conf.key_expiry_check, 'error')
        self.assertTrue(any("'shout'" in str(w.message) for w in caught))

    def test_schedule(self):
        schedule = {'foo': 'bar'}
        self.conf.schedule = schedule
        self.assertEqual(self.conf.schedule, schedule)

    @mock.patch('warnings.warn')
    def test_either_or(self, warn_mock):
        broker_url = self.conf.either_or('BROKER_URL')
        self.assertTrue(warn_mock.called)
        self.assertEqual(broker_url, self.app.conf.broker_url)


class test_BrokerFallbackDeprecation(AppCase):
    def setup(self):
        pass

    def deprecation_messages(self, config):
        app = TestApp(config=config)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            RedBeatConfig(app)
        return [str(w.message) for w in caught if issubclass(w.category, DeprecationWarning)]

    def test_warns_when_inheriting_broker_settings(self):
        messages = self.deprecation_messages(
            {
                'BROKER_URL': 'redis://',
                'BROKER_TRANSPORT_OPTIONS': {'visibility_timeout': 3600},
            }
        )
        self.assertTrue(any('redbeat_redis_url' in m for m in messages))
        self.assertTrue(any('redbeat_redis_options' in m for m in messages))

    def test_warns_when_redbeat_settings_are_none(self):
        messages = self.deprecation_messages(
            {
                'broker_url': 'redis://',
                'broker_transport_options': {'visibility_timeout': 3600},
                'redbeat_redis_url': None,
                'redbeat_redis_options': None,
            }
        )
        self.assertTrue(any('redbeat_redis_url' in m for m in messages))
        self.assertTrue(any('redbeat_redis_options' in m for m in messages))

    def test_no_warning_for_explicit_redbeat_settings(self):
        messages = self.deprecation_messages(
            {
                'redbeat_redis_url': 'redis://',
                'redbeat_redis_options': {'socket_timeout': 1},
            }
        )
        self.assertEqual(messages, [])

    def test_warns_only_when_inheriting_broker_use_ssl(self):
        for config, warns in (
            ({'broker_use_ssl': True}, True),
            ({'broker_use_ssl': True, 'redbeat_redis_use_ssl': None}, True),
            ({'broker_use_ssl': True, 'redbeat_redis_use_ssl': False}, False),
            ({'broker_use_ssl': False}, False),
        ):
            with self.subTest(config):
                messages = self.deprecation_messages(config)
                self.assertEqual(any('redbeat_redis_use_ssl' in m for m in messages), warns)

    def test_no_options_warning_when_broker_options_empty(self):
        messages = self.deprecation_messages({'redbeat_redis_url': 'redis://'})
        self.assertFalse(any('redbeat_redis_options' in m for m in messages))

    def test_no_warning_for_redbeat_settings_under_a_namespace(self):
        # Django projects load settings with namespace='CELERY'
        class Settings:
            CELERY_BROKER_URL = 'redis://broker/0'
            CELERY_BROKER_TRANSPORT_OPTIONS = {'visibility_timeout': 3600}
            CELERY_REDBEAT_REDIS_URL = 'redis://redbeat/1'
            CELERY_REDBEAT_REDIS_OPTIONS = {'socket_timeout': 1}

        app = TestApp()
        app.config_from_object(Settings, namespace='CELERY')
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            conf = RedBeatConfig(app)

        messages = [str(w.message) for w in caught if issubclass(w.category, DeprecationWarning)]
        self.assertEqual(messages, [])
        self.assertEqual(conf.redis_url, 'redis://redbeat/1')
        self.assertEqual(conf.redbeat_redis_options, {'socket_timeout': 1})


class test_SettingsOfNone(AppCase):
    def setup(self):
        class Settings:
            CELERY_BROKER_URL = 'redis://broker/0'
            CELERY_BROKER_TRANSPORT_OPTIONS = {'visibility_timeout': 3600}
            CELERY_BROKER_USE_SSL = {'ssl_ca_certs': 'ca.pem'}
            CELERY_REDBEAT_REDIS_URL = None
            CELERY_REDBEAT_REDIS_OPTIONS = None
            CELERY_REDBEAT_REDIS_USE_SSL = None
            CELERY_REDBEAT_KEY_PREFIX = None
            CELERY_REDBEAT_LOCK_KEY = None

        self.app = Celery('test', set_as_current=False)
        self.app.config_from_object(Settings, namespace='CELERY')

    def test_none_falls_back_like_an_unset_setting(self):
        conf = RedBeatConfig(self.app)

        self.assertEqual(conf.redis_url, 'redis://broker/0')
        self.assertEqual(conf.redbeat_redis_options, {'visibility_timeout': 3600})
        self.assertEqual(conf.redis_use_ssl, {'ssl_ca_certs': 'ca.pem'})
        self.assertEqual(conf.key_prefix, 'redbeat:')

    def test_none_disables_the_lock(self):
        self.assertIsNone(RedBeatConfig(self.app).lock_key)

    def test_inherited_broker_options_are_not_forwarded(self):
        client = get_redis(self.app)
        self.assertNotIn('visibility_timeout', client.connection_pool.connection_kwargs)
