/// SAMPLE TEXT ONLY. The real voice and picture steps must be written and approved by doctors.
const firstAid = <String, List<String>>{
  'cardiology': [
    'Sit the person down and keep them calm.',
    'Loosen tight clothing.',
    'If they stop breathing, start chest compressions: hard and fast in the centre of the chest.',
  ],
  'trauma': [
    'Press firmly on the wound with a clean cloth.',
    'Do not remove anything stuck in the wound.',
    'Keep the person still and warm.',
  ],
  'default': [
    'Stay with the person and keep them calm.',
    'If they are unconscious but breathing, turn them on their side.',
    'Keep the phone near you: the ambulance crew may call.',
  ],
};

List<String> firstAidFor(String? specialty) => firstAid[specialty] ?? firstAid['default']!;
