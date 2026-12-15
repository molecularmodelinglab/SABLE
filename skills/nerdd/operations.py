"""Queue NERDD predictions without contacting the service."""

# Largest molecule count NERDD handles reliably per job, per module. Keep in step
# with MODULES in remote.py (a test enforces it): files execute in isolation here.
BATCH_SIZES = {
    'cypstrate': 50, 'cyplebrity': 50, 'hitdexter3': 50, 'np_scout': 50,
    'skin_doctor_cp': 25, 'fame3r': 10, 'awesom': 10,
}


def predict(inputs, context):
    module, molecules = inputs['module'], inputs['molecules']
    if len({row['id'] for row in molecules}) != len(molecules):
        raise ValueError('Molecule IDs must be unique')
    size = BATCH_SIZES[module]
    # Every chunk is an independently tracked NERDD job, submitted by the runtime.
    payloads = [{'module': module, 'molecules': molecules[start:start + size]}
                for start in range(0, len(molecules), size)]
    return context.submit_jobs('predictions', payloads)
