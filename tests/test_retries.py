from unittest import TestCase
from unittest.mock import Mock, patch

from redis.exceptions import ConnectionError, ResponseError, TimeoutError
from redis.sentinel import MasterNotFoundError

from redbeat.schedulers import RetryingConnection


class test_RetryingConnection(TestCase):
    def setUp(self):
        self.waits = []
        self.enterContext(patch('time.sleep', self.waits.append))
        self.enterContext(patch('time.monotonic', lambda: sum(self.waits)))

    def test_retries_until_redis_answers(self):
        for error in (ConnectionError, TimeoutError, MasterNotFoundError):
            with self.subTest(error=error.__name__):
                client = Mock(get=Mock(side_effect=[error(), 'value']))

                with self.assertLogs('celery.beat', level='WARNING'):
                    value = RetryingConnection(60, client).get('key', option=1)

                self.assertEqual(value, 'value')
                client.get.assert_called_with('key', option=1)

    def test_raises_the_redis_error_after_the_retry_period(self):
        client = Mock(get=Mock(side_effect=[ConnectionError('down')] * 9))

        with self.assertRaisesRegex(ConnectionError, 'down'):
            RetryingConnection(10, client).get('key')

        self.assertEqual(self.waits, [1, 2, 4, 8])

    def test_period_of_zero_does_not_retry(self):
        client = Mock(get=Mock(side_effect=[ConnectionError('down')] * 9))

        with self.assertRaises(ConnectionError):
            RetryingConnection(0, client).get('key')

        self.assertEqual(self.waits, [])

    def test_negative_period_never_gives_up(self):
        client = Mock(get=Mock(side_effect=[ConnectionError()] * 100 + ['value']))

        self.assertEqual(RetryingConnection(-1, client).get('key'), 'value')
        self.assertEqual(max(self.waits), 30)

    def test_other_errors_are_not_retried(self):
        client = Mock(get=Mock(side_effect=ResponseError('wrong type')))

        with self.assertRaises(ResponseError):
            RetryingConnection(60, client).get('key')

        self.assertEqual(self.waits, [])
