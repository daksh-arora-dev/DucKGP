import { useState, type FormEvent } from 'react';
import { supabase } from '../lib/supabase';
import Duck from '../components/Duck';

interface ProfileSetupProps {
  userId: string;
  onComplete: () => void;
}

export default function ProfileSetup({
  userId,
  onComplete,
}: ProfileSetupProps) {

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    // Extract values from the form
    const form = new FormData(event.currentTarget);

    const get = (field: string) =>
      String(form.get(field) ?? '').trim();

    const yearText = get('year_of_study');
    const year = yearText ? Number(yearText) : null;

    if (year === null || !Number.isInteger(year) || year < 1 || year > 7) {
      setError('Enter a valid study year.');
      return;
    }

    setLoading(true);
    setError('');

    try {
      // Insert student profile into PostgreSQL
      const { error: insertError } = await supabase
        .from('profiles')
        .insert({
          id: userId,
          full_name: get('full_name'),
          roll_number: get('roll_number'),
          institute_email: get('institute_email'),
          personal_email: get('personal_email'),
          department: get('department'),
          programme: get('programme'),
          year_of_study: year,
        });

      if (insertError) {
        throw insertError;
      }

      // Notify parent that profile creation succeeded
      onComplete();

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : 'Unable to save profile'
      );

    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="auth-page">
      <div className="auth-card profile-card">

        <Duck size={84} />
        <h1>DucKGP</h1>
        <h2>About You</h2>

        <p>Just a few details.</p>

        <form onSubmit={handleSubmit} className="profile-form">

          <label htmlFor="profile-name">Full name</label>
          <input
            id="profile-name"
            name="full_name"
            type="text"
            placeholder="Your full name"
            required
          />

          <label htmlFor="profile-roll-number">Roll number</label>
          <input id="profile-roll-number" name="roll_number" type="text" required />

          <label htmlFor="profile-institute-email">Institute email</label>
          <input id="profile-institute-email" name="institute_email" type="email" required />

          <label htmlFor="profile-personal-email">Personal email</label>
          <input id="profile-personal-email" name="personal_email" type="email" required />

          <label htmlFor="profile-department">Department</label>
          <input
            id="profile-department"
            name="department"
            type="text"
            placeholder="Your department"
            required
          />

          <label htmlFor="profile-programme">Programme</label>
          <input id="profile-programme" name="programme" type="text" required />

          <label htmlFor="profile-year">Study year</label>
          <input
            id="profile-year"
            name="year_of_study"
            type="number"
            min="1"
            max="7"
          />

          {error && (
            <p className="auth-error">{error}</p>
          )}

          <button type="submit" disabled={loading}>
            {loading ? 'Saving…' : 'Continue'}
          </button>

        </form>
      </div>
    </div>
  );
}
