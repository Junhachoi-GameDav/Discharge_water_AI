"""Optional profile schema tests; no TensorFlow import or inference required."""
import unittest
import pandas as pd
from services.inference.water_level import (
    prepare_optional_inputs, REQUIRED_OBSERVATION_COLUMNS,
    OPTIONAL_PROFILE_COLUMNS, OPTIONAL_ZERO_COLUMNS,
)


class OptionalProfileInputsTest(unittest.TestCase):
    def observations(self):
        return pd.DataFrame({column:[1.0,2.0] for column in REQUIRED_OBSERVATION_COLUMNS})

    def test_missing_optional_profiles_are_unavailable_and_do_not_mutate_source(self):
        original=self.observations()
        prepared,metadata=prepare_optional_inputs(original)
        self.assertEqual(metadata['absentColumns'],list(OPTIONAL_PROFILE_COLUMNS))
        self.assertEqual(list(original.columns),list(REQUIRED_OBSERVATION_COLUMNS))
        for column in OPTIONAL_PROFILE_COLUMNS:
            if column in OPTIONAL_ZERO_COLUMNS:
                self.assertTrue(prepared[column].eq(0).all())
            else:
                self.assertTrue(prepared[column].isna().all())
        self.assertFalse(metadata['sourceCsvModified'])

    def test_present_optional_values_are_preserved(self):
        original=self.observations()
        original[OPTIONAL_PROFILE_COLUMNS[0]]=[0.2,0.3]
        prepared,metadata=prepare_optional_inputs(original)
        self.assertEqual(prepared[OPTIONAL_PROFILE_COLUMNS[0]].tolist(),[0.2,0.3])
        self.assertNotIn(OPTIONAL_PROFILE_COLUMNS[0],metadata['absentColumns'])

    def test_required_observation_cannot_be_synthesized(self):
        original=self.observations().drop(columns=REQUIRED_OBSERVATION_COLUMNS[0])
        with self.assertRaisesRegex(ValueError,'Required observation columns missing'):
            prepare_optional_inputs(original)


if __name__=='__main__':
    unittest.main()
