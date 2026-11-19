export const SAMPLE_DOCS = Object.freeze([
  { docId: 'db-two-phase', title: 'Two-phase commit', content: 'Two-phase commit is an atomic commit protocol for distributed databases. In the prepare phase, each participant records its vote durably. The coordinator commits only when every participant votes yes. A failed coordinator can leave prepared participants blocked until the decision is recovered.' },
  { docId: 'db-replication', title: 'Replication and consensus', content: 'Replication keeps copies of data on multiple nodes. Consensus protocols such as Raft elect a leader and replicate an ordered log using a majority quorum. Consensus concerns agreement among replicas; it should not be confused with atomic commit across independent transactions.' },
  { docId: 'java-memory', title: 'Java happens-before', content: 'The Java memory model defines visibility and ordering between threads. A monitor unlock happens-before a later lock on the same monitor. A write to a volatile field happens-before a subsequent read of that field. Visibility alone does not make a compound increment atomic.' },
  { docId: 'java-collections', title: 'Java hash collections', content: 'HashMap stores key-value associations using hash buckets. Equal keys must have equal hash codes. Mutating fields used by a key hashCode after insertion can make that key difficult to retrieve. ConcurrentHashMap supports concurrent access but compound workflows may still require atomic operations.' },
  { docId: 'opt-gradient', title: 'Gradient descent', content: 'Gradient descent updates parameters in the direction opposite to the gradient. The learning rate controls the step size. A step that is too large can diverge, while a very small step may converge slowly. Convexity helps characterize global minimizers.' },
  { docId: 'net-congestion', title: 'Network congestion control', content: 'TCP congestion control adjusts the amount of data in flight according to network feedback. Slow start increases the congestion window rapidly until loss or a threshold. Congestion control protects the network; flow control protects the receiver buffer.' },
]);
export const SAMPLE_QUERIES = Object.freeze([
  { query: 'Why can participants wait when the commit coordinator crashes?', relevant: ['db-two-phase'] },
  { query: 'How does a majority of replicas agree on an ordered log?', relevant: ['db-replication'] },
  { query: 'Does a volatile variable make an increment atomic?', relevant: ['java-memory'] },
  { query: 'Why does changing a key hash code break lookup?', relevant: ['java-collections'] },
  { query: 'What happens when the optimization step size is too large?', relevant: ['opt-gradient'] },
  { query: 'What is the difference between congestion control and flow control?', relevant: ['net-congestion'] },
]);
