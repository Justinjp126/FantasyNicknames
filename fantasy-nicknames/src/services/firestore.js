import {
  doc,
  getDoc,
  collection,
  getDocs,
  updateDoc,
  increment,
  query,
  orderBy,
} from "firebase/firestore";
import { db } from "../firebase";

/**
 * Fetch the player catalog from meta/catalog.
 * Returns { players: [...] }
 */
export async function fetchPlayerCatalog() {
  const docRef = doc(db, "meta", "catalog");
  const docSnap = await getDoc(docRef);
  if (!docSnap.exists()) {
    return { players: [] };
  }
  return docSnap.data();
}

/**
 * Fetch a single player document by slug.
 */
export async function fetchPlayerBySlug(slug) {
  const docRef = doc(db, "players", slug);
  const docSnap = await getDoc(docRef);
  if (!docSnap.exists()) {
    return null;
  }
  return { id: docSnap.id, ...docSnap.data() };
}

/**
 * Fetch nicknames subcollection for a player.
 * sortBy: 'upvotes' (default) or 'createdAt'
 */
export async function fetchNicknames(slug, sortBy = "upvotes") {
  const nickRef = collection(db, "players", slug, "nicknames");
  const orderField = sortBy === "createdAt" ? "createdAt" : "upvotes";
  const q = query(nickRef, orderBy(orderField, "desc"));
  const snap = await getDocs(q);
  return snap.docs.map((d) => ({ id: d.id, ...d.data() }));
}

/**
 * Toggle an upvote on a nickname.
 * delta: +1 or -1
 */
export async function toggleUpvote(slug, nicknameId, delta) {
  const nickRef = doc(db, "players", slug, "nicknames", nicknameId);
  await updateDoc(nickRef, {
    upvotes: increment(delta),
  });
}
