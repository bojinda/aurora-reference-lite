"""Fictional multi-paragraph material for offline capacity qualification."""

MODULES = {
'Agreement': (
    'The department shall give each employee a written notice before changing the assigned rotation. A representative may ask the scheduling office to verify the original roster and the time at which the notice was delivered.',
    'If a relief position is vacant, the supervisor must offer the assignment to qualified staff in the order shown on the roster. The employee may decline without affecting the order used for the next assignment.',
    'The parties shall review any disputed record at the next scheduled meeting. An accepted correction must identify the original entry, state the reason for the change and preserve the date on which the first entry was signed.',
    'Where the shift continues past midnight, the reporting date remains the date on which the employee started work. The supervisor shall record any departure from the normal procedure in the local operations register.',
    'The office shall allow the employee to inspect the record and request a copy. An administrative deadline may be extended by written agreement when the appropriate records are temporarily unavailable.',
    'The board shall give its decision in writing and cite the provision under which it acted. Any supporting note that contains private information must remain with the authorized records custodian.',
),
'Maintenance': (
    'Before opening the inspection panel, isolate the feed at the control cabinet. Confirm the indicator is extinguished and record the equipment serial number and the name of the operator overseeing the service.',
    'Inspect the seals and hoses for discoloration, cracking, pinching or loose fittings. Replace any leaking component with the part identified on the service chart. Do not return the unit to service until the cabinet has been checked.',
    'Record the baseline reading after the test bench has reached room temperature. Compare it with the previous maintenance record and the approved range printed on the technical data sheet.',
    'If the service indicator changes unexpectedly, suspend the test, return the switch to its neutral position and mark the equipment pending inspection. Contact the field office before attaching a different power source.',
    'At the end of the inspection, remove instruments in reverse order and attach the protection covers. Make sure the log includes the model, revision, location and the next scheduled maintenance interval.',
    'Document any deviation, including the adjustment requested and the values measured before and afterwards. Retain the original worksheet and write the correction in the maintenance register.',
    'Consult the illustrated parts guide before replacing assemblies with multiple variants. Check the permitted size, the connection type and the compatible firmware. Photograph the routing before removing the original cable.',
    'If a threaded fitting binds, withdraw it and inspect the surfaces for damage. Clean both sections with the approved materials and obtain confirmation from the technician before tightening the assembly.',
    'Leave the work area accessible until the supervisor has observed the final operational test. Record the measured clearance and verify that all inspection equipment has been accounted for.',
    'Use both instruments when the reading is near the allowable maximum. If the readings differ, check the reference standard before repeating the test and hold the equipment for review.',
),
}

def passages(volume, size, kind, density):
    sentences = MODULES[kind]
    for number in range(size):
        length = density + (number % 7) // 2 - 1
        title = f'{kind} volume {volume} section {number + 1}.'
        yield ' '.join([title, *(sentences[(number + offset) % len(sentences)]
                                for offset in range(length))]) + '\n'
