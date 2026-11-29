import unittest
from monitor import parse_smart,classify
class TestMonitor(unittest.TestCase):
    def test_nvme(self):
        x=parse_smart({"smart_status":{"passed":True},"nvme_smart_health_information_log":{"temperature":35,"percentage_used":2,"data_units_written":1000,"media_errors":0}})
        self.assertEqual(x["smart_status"],"OK")
        self.assertEqual(x["wear"],2)
        self.assertEqual(x["written"],0.512)
        self.assertEqual(x["media_errors"],0)
    def test_missing(self):
        x=parse_smart({})
        self.assertIsNone(x["temperature"])
        self.assertEqual(x["smart_status"],"non disponible")
    def test_journal(self):
        self.assertEqual(classify({"_TRANSPORT":"kernel","MESSAGE":"USB disconnect"}),"usb_errors")
        self.assertEqual(classify({"_TRANSPORT":"kernel","MESSAGE":"EXT4-fs error"}),"io_errors")
        self.assertEqual(classify({"CONTAINER_NAME":"homeassistant","MESSAGE":"database disk image is malformed"}),"sqlite_errors")
        self.assertIsNone(classify({"MESSAGE":"USB disconnect"}))
