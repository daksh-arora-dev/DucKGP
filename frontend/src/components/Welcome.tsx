import { motion } from 'motion/react';
import Duck from './Duck';

export default function Welcome({ name }: { name?: string }) {
  const first = name?.trim().split(/\s+/)[0];
  const hour = new Date().getHours();
  const time = hour < 5 ? 'Up late' : hour < 12 ? 'Good morning' : hour < 17 ? 'Good afternoon' : 'Good evening';

  return (
    <motion.div className="welcome" initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}>
      <div className="welcome-duck"><div className="duck-glow" aria-hidden="true" /><Duck size={164} /></div>
      <h1>{time}{first ? `, ${first}` : ''}.</h1>
    </motion.div>
  );
}
